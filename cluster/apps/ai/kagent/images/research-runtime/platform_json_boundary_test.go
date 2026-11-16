package agent

import (
	"context"
	"encoding/json"
	"fmt"
	"iter"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	configv1 "github.com/kagent-dev/kagent/go/api/gen/kagent/config/v1"
	adkagent "google.golang.org/adk/v2/agent"
	adkmodel "google.golang.org/adk/v2/model"
	"google.golang.org/adk/v2/runner"
	"google.golang.org/genai"
)

func TestResearchControlJSONScanner(t *testing.T) {
	for _, tc := range []struct {
		name    string
		chunks  []string
		want    string
		invalid bool
	}{
		{"nested_escape", []string{`  {"s":"escaped \\\" }`, ` {", "a":[{"n":1},2]}`, `trailing echo`}, `{"s":"escaped \\\" } {", "a":[{"n":1},2]}`, false},
		{"same_chunk_tail", []string{`{"ok":true}} more`}, `{"ok":true}`, false},
		{"non_json", []string{`preamble {"ok":true}`}, "", true},
		{"invalid_json", []string{`{"ok": }`}, "", true},
		{"unbalanced", []string{`{"x":[}`}, "", true},
		{"truncated", []string{`{"ok":`}, "", false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var scan controlJSONScanner
			var got string
			var invalid bool
			for _, chunk := range tc.chunks {
				var done bool
				got, done, invalid = scan.add(chunk)
				if done || invalid {
					break
				}
			}
			if got != tc.want || invalid != tc.invalid {
				t.Fatalf("got=%q invalid=%v", got, invalid)
			}
		})
	}
}

type scriptedControlModel struct {
	events    []*adkmodel.LLMResponse
	delivered int
	closed    bool
}

func (m *scriptedControlModel) Name() string { return "scripted" }
func (m *scriptedControlModel) GenerateContent(ctx context.Context, _ *adkmodel.LLMRequest, _ bool) iter.Seq2[*adkmodel.LLMResponse, error] {
	return func(yield func(*adkmodel.LLMResponse, error) bool) {
		defer func() { m.closed = true }()
		for _, event := range m.events {
			if ctx.Err() != nil {
				return
			}
			m.delivered++
			if !yield(event, nil) {
				return
			}
		}
	}
}
func controlEvent(text string, partial, thought bool) *adkmodel.LLMResponse {
	return &adkmodel.LLMResponse{Partial: partial, Content: &genai.Content{Role: "model", Parts: []*genai.Part{{Text: text, Thought: thought}}}}
}

func TestResearchControlJSONEventSemantics(t *testing.T) {
	tests := []struct {
		name   string
		events []*adkmodel.LLMResponse
		want   string
		count  int
		final  bool
	}{
		{"thought_and_chunks", []*adkmodel.LLMResponse{controlEvent(`{not output}`, true, true), controlEvent(` {"text":"é\\`, true, false), controlEvent(`\"}x","x":[1,{"n":2}]}}echo`, true, false), controlEvent(`not read`, true, false)}, `{"text":"é\\\"}x","x":[1,{"n":2}]}`, 3, true},
		{"truncated", []*adkmodel.LLMResponse{controlEvent(`{"partial":`, true, false)}, "", 1, false},
		{"invalid", []*adkmodel.LLMResponse{controlEvent(`{"bad":}`, true, false)}, "", 1, false},
		{"final_only", []*adkmodel.LLMResponse{controlEvent(`{"ok":true}}tail`, false, false)}, `{"ok":true}`, 1, true},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			base := &scriptedControlModel{events: tc.events}
			wrapped := platformControlModel{base}
			var out []*adkmodel.LLMResponse
			for event, err := range wrapped.GenerateContent(t.Context(), &adkmodel.LLMRequest{}, true) {
				if err != nil {
					t.Fatal(err)
				}
				out = append(out, event)
			}
			if !base.closed || base.delivered != tc.count {
				t.Fatalf("cleanup=%v delivered=%d", base.closed, base.delivered)
			}
			if tc.final {
				if len(out) != 1 || out[0].Partial || !out[0].TurnComplete || out[0].Content.Parts[0].Text != tc.want || out[0].UsageMetadata != nil {
					t.Fatalf("invalid final: %+v", out)
				}
			} else if len(out) != len(tc.events) || out[0] != tc.events[0] {
				t.Fatal("invalid or truncated stream changed")
			}
		})
	}
	t.Run("reported_usage_preserved", func(t *testing.T) {
		event := controlEvent(`{"ok":true}`, false, false)
		event.UsageMetadata = &genai.GenerateContentResponseUsageMetadata{PromptTokenCount: 7, CandidatesTokenCount: 9, TotalTokenCount: 16}
		base := &scriptedControlModel{events: []*adkmodel.LLMResponse{event}}
		for final, err := range (platformControlModel{base}).GenerateContent(t.Context(), &adkmodel.LLMRequest{}, true) {
			if err != nil || !base.closed || final.UsageMetadata == nil || final.UsageMetadata.TotalTokenCount != 16 {
				t.Fatal("reported usage or provider cleanup was lost")
			}
		}
	})
	t.Run("downstream_cancellation", func(t *testing.T) {
		base := &scriptedControlModel{events: []*adkmodel.LLMResponse{controlEvent("non-json", true, false), controlEvent("unread", true, false)}}
		for _, err := range (platformControlModel{base}).GenerateContent(t.Context(), &adkmodel.LLMRequest{}, true) {
			if err != nil {
				t.Fatal(err)
			}
			break
		}
		if !base.closed || base.delivered != 1 {
			t.Fatal("downstream cancellation did not stop provider iterator")
		}
	})
}

func TestResearchControlFactoryStreamingJSONBoundary(t *testing.T) {
	t.Setenv("OPENAI_API_KEY", "fixture-key")
	t.Setenv("KAGENT_PLATFORM_CONTROL", "1")
	t.Setenv("KAGENT_PLATFORM_MCP_ONLY", "")
	disconnected := make(chan struct{}, 1)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "text/event-stream")
		flusher := w.(http.Flusher)
		for _, chunk := range []string{` {"nested":[`, `{"message":"quoted } and \\\" brace"}],"ok":true}`, `THIS TAIL MUST NOT BE NEEDED`} {
			if strings.HasPrefix(chunk, "THIS TAIL") {
				select {
				case <-r.Context().Done():
					disconnected <- struct{}{}
					return
				case <-time.After(4 * time.Second):
					return
				}
			}
			data, _ := json.Marshal(map[string]any{"id": "fixture", "object": "chat.completion.chunk", "model": "fixture", "choices": []any{map[string]any{"index": 0, "delta": map[string]any{"content": chunk}}}})
			fmt.Fprintf(w, "data: %s\n\n", data)
			flusher.Flush()
		}
	}))
	defer server.Close()
	stream := true
	cfg := &configv1.ADKConfig{Agent: &configv1.ADKAgentConfig{Model: &configv1.ADKModelConfig{Model: "gpt-4o", Provider: &configv1.ADKModelConfig_Openai{Openai: &configv1.ADKOpenAI{BaseUrl: server.URL}}}, Stream: &stream}}
	root, err := CreateGoogleADKAgent(t.Context(), cfg, "fixture", nil)
	if err != nil {
		t.Fatal(err)
	}
	r, err := runner.NewInMemory("fixture", root)
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(t.Context(), 3*time.Second)
	defer cancel()
	var finals []string
	partial := 0
	for event, err := range r.Run(ctx, "owner", "session", genai.NewContentFromText("fixture", genai.RoleUser), adkagent.RunConfig{StreamingMode: adkagent.StreamingModeSSE}) {
		if err != nil {
			t.Fatal(err)
		}
		if event.Content == nil {
			continue
		}
		for _, part := range event.Content.Parts {
			if part.Thought || part.Text == "" {
				continue
			}
			if event.Partial {
				partial++
			} else {
				finals = append(finals, part.Text)
			}
		}
	}
	if partial != 0 || len(finals) != 1 || !json.Valid([]byte(finals[0])) || strings.Contains(finals[0], "TAIL") {
		t.Fatalf("partial=%d finals=%v", partial, finals)
	}
	select {
	case <-disconnected:
	case <-time.After(time.Second):
		t.Fatal("provider stream was not closed at JSON boundary")
	}
}
