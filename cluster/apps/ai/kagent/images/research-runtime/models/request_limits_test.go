package models

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/openai/openai-go/v3"
	"github.com/openai/openai-go/v3/option"
	"google.golang.org/adk/v2/model"
	"google.golang.org/genai"
)

func TestResearchRequestOutputSettings(t *testing.T) {
	for _, scenario := range []struct {
		name          string
		completion    bool
		requestTokens int32
		want          float64
	}{
		{"Given a writer model, when a critic requests a smaller output, assert that max_tokens uses the critic setting", false, 16384, 16384},
		{"Given a completion-token model, when a critic requests a smaller output, assert that only max_completion_tokens is overridden", true, 16384, 16384},
		{"Given a writer model, when a request omits its output setting, assert that the model default is preserved", false, 0, 65536},
	} {
		t.Run(scenario.name, func(t *testing.T) {
			var sent map[string]any
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if err := json.NewDecoder(r.Body).Decode(&sent); err != nil {
					t.Error(err)
				}
				w.Header().Set("Content-Type", "application/json")
				_, _ = w.Write([]byte(`{"id":"fixture","object":"chat.completion","model":"fixture","choices":[{"index":0,"message":{"role":"assistant","content":"Reviewed"},"finish_reason":"stop"}]}`))
			}))
			defer server.Close()
			base := int64(65536)
			config := &OpenAIConfig{Model: "fixture", MaxTokens: &base}
			field, absent := "max_tokens", "max_completion_tokens"
			if scenario.completion {
				config.MaxTokens, config.MaxCompletionTokens = nil, &base
				field, absent = absent, field
			}
			llm := &OpenAIModel{Config: config, Client: openai.NewClient(option.WithAPIKey("fixture"), option.WithBaseURL(server.URL), option.WithMaxRetries(0))}
			for _, err := range llm.GenerateContent(t.Context(), &model.LLMRequest{Config: &genai.GenerateContentConfig{MaxOutputTokens: scenario.requestTokens}}, false) {
				if err != nil {
					t.Fatal(err)
				}
			}
			if sent[field] != scenario.want || sent[absent] != nil {
				t.Fatalf("wrong serialized generation settings: %v", sent)
			}
		})
	}
}
