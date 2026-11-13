package models

import (
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"

	"github.com/openai/openai-go/v3"
	"github.com/openai/openai-go/v3/option"
	adkmodel "google.golang.org/adk/v2/model"
	"google.golang.org/genai"
)

func TestResearchReasoningContinuation(t *testing.T) {
	t.Run("Given reasoning and a call on one part, when history is serialized, assert that neither is dropped", func(t *testing.T) {
		messages, _ := genaiContentsToOpenAIMessages([]*genai.Content{
			{Role: "model", Parts: []*genai.Part{{Thought: true, Text: "Keep the plan.", FunctionCall: &genai.FunctionCall{ID: "combined", Name: "lookup", Args: map[string]any{}}}}},
			{Role: "user", Parts: []*genai.Part{{FunctionResponse: &genai.FunctionResponse{ID: "combined", Name: "lookup", Response: map[string]any{"output": "evidence"}}}}},
		}, nil)
		encoded, err := json.Marshal(messages)
		if err != nil {
			t.Fatal(err)
		}
		var wire []map[string]any
		if err := json.Unmarshal(encoded, &wire); err != nil {
			t.Fatal(err)
		}
		if len(wire) != 2 || wire[0]["reasoning_content"] != "Keep the plan." || len(wire[0]["tool_calls"].([]any)) != 1 || wire[1]["tool_call_id"] != "combined" {
			t.Fatalf("combined reasoning and call were lost: %s", encoded)
		}
	})
	for _, scenario := range []struct {
		name    string
		stream  bool
		reason  string
		present bool
	}{
		{"Given streamed reasoning, when a tool completes, assert that its exact continuation state is replayed", true, "Keep this plan across the tool result.", true},
		{"Given non-streamed reasoning, when a tool completes, assert that its exact continuation state is replayed", false, "Keep this plan across the tool result.", true},
		{"Given an empty reasoning field, when a tool completes, assert that the required empty field and content survive", false, "", true},
		{"Given a provider without reasoning fields, when history is replayed, assert that assistant roles survive without adding an extension field", false, "", false},
	} {
		t.Run(scenario.name, func(t *testing.T) {
			captured := make(chan map[string]any, 3)
			var requests atomic.Int32
			service := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				var body map[string]any
				if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
					t.Error(err)
					w.WriteHeader(http.StatusBadRequest)
					return
				}
				captured <- body
				n := requests.Add(1)
				call := map[string]any{"id": "look", "type": "function", "function": map[string]any{"name": "lookup", "arguments": "{}"}}
				if n == 1 && scenario.stream {
					w.Header().Set("Content-Type", "text/event-stream")
					for _, delta := range []map[string]any{
						{"role": "assistant", "reasoning_content": "Keep this "},
						{"reasoning_content": "plan across the tool result."},
						{"tool_calls": []any{map[string]any{"index": 0, "id": "look", "type": "function", "function": map[string]any{"name": "lookup", "arguments": "{}"}}}},
					} {
						chunk, _ := json.Marshal(map[string]any{"id": "fixture", "object": "chat.completion.chunk", "choices": []any{map[string]any{"index": 0, "delta": delta}}})
						_, _ = fmt.Fprintf(w, "data: %s\n\n", chunk)
					}
					_, _ = fmt.Fprint(w, "data: {\"id\":\"fixture\",\"object\":\"chat.completion.chunk\",\"choices\":[{\"index\":0,\"delta\":{},\"finish_reason\":\"tool_calls\"}]}\n\ndata: [DONE]\n\n")
					return
				}
				message := map[string]any{"role": "assistant", "content": "Reviewed", "reasoning_content": "Check finished."}
				finish := "stop"
				if n == 1 {
					message = map[string]any{"role": "assistant", "content": "", "reasoning_content": scenario.reason, "tool_calls": []any{call}}
					finish = "tool_calls"
				}
				if !scenario.present {
					delete(message, "reasoning_content")
				}
				w.Header().Set("Content-Type", "application/json")
				_ = json.NewEncoder(w).Encode(map[string]any{"id": "fixture", "object": "chat.completion", "model": "fixture", "choices": []any{map[string]any{"index": 0, "message": message, "finish_reason": finish}}})
			}))
			defer service.Close()
			llm := &OpenAIModel{Config: &OpenAIConfig{Model: "fixture"}, Client: openai.NewClient(option.WithAPIKey("fixture"), option.WithBaseURL(service.URL), option.WithMaxRetries(0))}
			config := &genai.GenerateContentConfig{Tools: []*genai.Tool{{FunctionDeclarations: []*genai.FunctionDeclaration{{Name: "lookup", ParametersJsonSchema: map[string]any{"type": "object", "properties": map[string]any{}}}}}}}
			run := func(contents []*genai.Content, stream bool) *genai.Content {
				t.Helper()
				var final *genai.Content
				for response, err := range llm.GenerateContent(t.Context(), &adkmodel.LLMRequest{Contents: contents, Config: config}, stream) {
					if err != nil {
						t.Fatal(err)
					}
					if response.ErrorCode != "" {
						t.Fatal(response.ErrorMessage)
					}
					if !response.Partial {
						final = response.Content
					}
				}
				if final == nil {
					t.Fatal("missing completed response")
				}
				return final
			}
			contents := []*genai.Content{genai.NewContentFromText("Look up evidence.", genai.RoleUser)}
			first := run(contents, scenario.stream)
			<-captured
			foundThought := false
			for _, part := range first.Parts {
				if part.Thought {
					foundThought = part.Text == scenario.reason
				} else if scenario.reason != "" && strings.Contains(part.Text, scenario.reason) {
					t.Fatal("reasoning was mixed into visible answer text")
				}
			}
			if foundThought != scenario.present {
				t.Fatal("reasoning continuation state was discarded")
			}
			contents = append(contents, first, &genai.Content{Role: "user", Parts: []*genai.Part{{FunctionResponse: &genai.FunctionResponse{ID: "look", Name: "lookup", Response: map[string]any{"output": "source evidence"}}}}})
			second := run(contents, false)
			sent := <-captured
			messages := sent["messages"].([]any)
			assistant := messages[1].(map[string]any)
			reasoning, hasReasoning := assistant["reasoning_content"]
			if assistant["role"] != "assistant" || hasReasoning != scenario.present || (scenario.present && (reasoning != scenario.reason || assistant["content"] != "")) || messages[2].(map[string]any)["tool_call_id"] != "look" {
				t.Fatalf("wrong tool continuation wire message: %v", assistant)
			}
			contents = append(contents, second, genai.NewContentFromText("Another question.", genai.RoleUser))
			run(contents, false)
			messages = (<-captured)["messages"].([]any)
			previousAnswer := messages[3].(map[string]any)
			previousReasoning, previousHasReasoning := previousAnswer["reasoning_content"]
			if previousAnswer["role"] != "assistant" || previousAnswer["content"] != "Reviewed" || previousHasReasoning != scenario.present || (scenario.present && previousReasoning != "Check finished.") {
				t.Fatalf("earlier assistant state was lost or relabeled as a user: %v", previousAnswer)
			}
		})
	}
}
