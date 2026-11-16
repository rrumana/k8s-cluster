package models

import (
	"bytes"
	"context"
	"fmt"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/openai/openai-go/v3"
	"github.com/openai/openai-go/v3/option"
	"google.golang.org/adk/v2/model"
)

func TestResearchProviderStreamTelemetry(t *testing.T) {
	for _, tc := range []struct {
		name     string
		deadline bool
		finish   bool
	}{{"complete", false, true}, {"deadline", true, false}, {"provider_eof", false, false}} {
		t.Run(tc.name, func(t *testing.T) {
			var logs bytes.Buffer
			previous := slog.Default()
			slog.SetDefault(slog.New(slog.NewJSONHandler(&logs, nil)))
			defer slog.SetDefault(previous)
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				w.Header().Set("Content-Type", "text/event-stream")
				fmt.Fprint(w, "data: {\"id\":\"fixture\",\"choices\":[{\"index\":0,\"delta\":{\"reasoning_content\":\"SECRET_REASON\"}}]}\n\n")
				fmt.Fprint(w, "data: {\"id\":\"fixture\",\"choices\":[{\"index\":0,\"delta\":{\"content\":\"SECRET_CONTENT\",\"tool_calls\":[{\"index\":0,\"id\":\"call_fixture\",\"type\":\"function\",\"function\":{\"name\":\"search_public_web\",\"arguments\":\"{\\\"q\\\":\\\"SECRET_ARGUMENT\\\"}\"}}]}}]}\n\n")
				w.(http.Flusher).Flush()
				if tc.finish {
					fmt.Fprint(w, "data: {\"id\":\"fixture\",\"choices\":[{\"index\":0,\"delta\":{},\"finish_reason\":\"tool_calls\"}]}\n\ndata: [DONE]\n\n")
					return
				}
				if tc.deadline {
					<-r.Context().Done()
				}
			}))
			defer server.Close()
			ctx := WithPlatformTurn(t.Context(), "cc209ced-07ec-4f13-9d0d-6c739121b805")
			if tc.deadline {
				var cancel context.CancelFunc
				ctx, cancel = context.WithTimeout(ctx, 100*time.Millisecond)
				defer cancel()
			}
			llm := &OpenAIModel{Config: &OpenAIConfig{Model: "fixture"}, Client: openai.NewClient(option.WithAPIKey("fixture"), option.WithBaseURL(server.URL), option.WithMaxRetries(0))}
			for _, err := range llm.GenerateContent(ctx, &model.LLMRequest{}, true) {
				if err != nil {
					t.Fatal(err)
				}
			}
			text := logs.String()
			for _, secret := range []string{"SECRET_REASON", "SECRET_CONTENT", "SECRET_ARGUMENT"} {
				if strings.Contains(text, secret) {
					t.Fatal("delta contents leaked to logs")
				}
			}
			for _, want := range []string{`"turn_id":"cc209ced-07ec-4f13-9d0d-6c739121b805"`, `"reasoning_deltas":1`, `"content_deltas":1`, `"tool_argument_deltas":1`, `"first_wire_ms":`, `"first_delta_ms":`, `"last_delta_age_ms":`} {
				if !strings.Contains(text, want) {
					t.Fatalf("missing telemetry %s: %s", want, text)
				}
			}
			category := "provider"
			if tc.finish {
				category = "normal"
			}
			if tc.deadline {
				category = "deadline"
			}
			if !strings.Contains(text, `"category":"`+category+`"`) {
				t.Fatalf("wrong category: %s", text)
			}
			if tc.finish && !strings.Contains(text, `"finish_reason":"tool_calls"`) {
				t.Fatalf("finish reason missing: %s", text)
			}
		})
	}
}

func TestResearchProviderEmptyWireIsNotGenerationProgress(t *testing.T) {
	var logs bytes.Buffer
	previous := slog.Default()
	slog.SetDefault(slog.New(slog.NewJSONHandler(&logs, nil)))
	defer slog.SetDefault(previous)
	s := newPlatformStreamTelemetry(WithPlatformControl(t.Context()))
	s.wire()
	s.completed("", nil)
	for _, want := range []string{`"wire_chunks":1`, `"first_delta_ms":-1`, `"last_delta_age_ms":-1`} {
		if !strings.Contains(logs.String(), want) {
			t.Fatalf("empty frame counted as generation: %s", logs.String())
		}
	}
}
