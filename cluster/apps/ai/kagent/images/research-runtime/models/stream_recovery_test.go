package models

import (
	"fmt"
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/openai/openai-go/v3"
	"github.com/openai/openai-go/v3/option"
	"google.golang.org/adk/v2/model"
)

func TestResearchStreamInterruptionDiscardsIncompleteCalls(t *testing.T) {
	for _, tc := range []struct {
		name, arguments, finish string
		wantCall                bool
	}{
		{"clean EOF during tool JSON", `{"query":`, "", false},
		{"backend error finish", `{}`, "error", false},
		{"invalid completed arguments", `{"query":`, "tool_calls", false},
		{"complete tool generation", `{"query":"evidence"}`, "tool_calls", true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				w.Header().Set("Content-Type", "text/event-stream")
				fmt.Fprintf(w, "data: {\"id\":\"fixture\",\"choices\":[{\"index\":0,\"delta\":{\"tool_calls\":[{\"index\":0,\"id\":\"call_fixture\",\"type\":\"function\",\"function\":{\"name\":\"search_public_web\",\"arguments\":%q}}]}}]}\n\n", tc.arguments)
				if tc.finish != "" {
					fmt.Fprintf(w, "data: {\"id\":\"fixture\",\"choices\":[{\"index\":0,\"delta\":{},\"finish_reason\":%q}]}\n\ndata: [DONE]\n\n", tc.finish)
				}
			}))
			defer server.Close()
			llm := &OpenAIModel{Config: &OpenAIConfig{Model: "fixture"}, Client: openai.NewClient(option.WithAPIKey("fixture"), option.WithBaseURL(server.URL), option.WithMaxRetries(0))}
			calls, failures := 0, 0
			for response, err := range llm.GenerateContent(t.Context(), &model.LLMRequest{}, true) {
				if err != nil {
					t.Fatal(err)
				}
				if response.ErrorCode != "" {
					failures++
				}
				if response.Content != nil {
					for _, p := range response.Content.Parts {
						if p.FunctionCall != nil {
							calls++
						}
					}
				}
			}
			if tc.wantCall {
				if calls != 1 || failures != 0 {
					t.Fatalf("calls=%d failures=%d", calls, failures)
				}
			} else if calls != 0 || failures != 1 {
				t.Fatalf("partial generation escaped: calls=%d failures=%d", calls, failures)
			}
		})
	}
}
