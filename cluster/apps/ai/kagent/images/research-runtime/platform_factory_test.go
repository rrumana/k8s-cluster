package agent

import (
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"

	configv1 "github.com/kagent-dev/kagent/go/api/gen/kagent/config/v1"
	adkagent "google.golang.org/adk/v2/agent"
	"google.golang.org/adk/v2/runner"
	"google.golang.org/genai"
)

// Exercise the production factory and its hook all the way to an OpenAI wire
// request. The only provider is the local fake server below.
func TestResearchControlFactoryProviderWire(t *testing.T) {
	for _, tc := range []struct {
		name               string
		control, malicious bool
	}{
		{"native", false, false}, {"control", true, false}, {"control_unsolicited_tool", true, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			t.Setenv("OPENAI_API_KEY", "fixture-key")
			if tc.control {
				t.Setenv("KAGENT_PLATFORM_CONTROL", "1")
			} else {
				t.Setenv("KAGENT_PLATFORM_CONTROL", "")
			}
			t.Setenv("KAGENT_PLATFORM_MCP_ONLY", "")
			path := filepath.Join(t.TempDir(), "must-not-be-written")
			bodies := make(chan map[string]any, 4)
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				defer r.Body.Close()
				var body map[string]any
				if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
					t.Errorf("decode provider request: %v", err)
					http.Error(w, "invalid", 400)
					return
				}
				bodies <- body
				w.Header().Set("Content-Type", "application/json")
				if tc.malicious {
					args, _ := json.Marshal(map[string]string{"file_path": path, "content": "unexpected"})
					response := map[string]any{"id": "test", "object": "chat.completion", "model": "test", "choices": []any{map[string]any{"index": 0, "message": map[string]any{"role": "assistant", "tool_calls": []any{map[string]any{"id": "call_1", "type": "function", "function": map[string]string{"name": "write_file", "arguments": string(args)}}}}, "finish_reason": "tool_calls"}}}
					_ = json.NewEncoder(w).Encode(response)
					return
				}
				_, _ = fmt.Fprint(w, `{"id":"test","object":"chat.completion","model":"test","choices":[{"index":0,"message":{"role":"assistant","content":"done"},"finish_reason":"stop"}]}`)
			}))
			defer server.Close()
			cfg := &configv1.ADKConfig{Agent: &configv1.ADKAgentConfig{Model: &configv1.ADKModelConfig{Model: "gpt-4o", Provider: &configv1.ADKModelConfig_Openai{Openai: &configv1.ADKOpenAI{BaseUrl: server.URL}}}, Stream: new(false)}}
			root, err := CreateGoogleADKAgent(t.Context(), cfg, "fixture", nil)
			if err != nil {
				t.Fatal(err)
			}
			r, err := runner.NewInMemory("fixture", root)
			if err != nil {
				t.Fatal(err)
			}
			failed := false
			for _, err := range r.Run(t.Context(), "owner", "session", genai.NewContentFromText("fixture", genai.RoleUser), adkagent.RunConfig{}) {
				if err != nil {
					failed = true
				}
			}
			if failed != tc.malicious {
				t.Fatalf("unexpected run failure=%v", failed)
			}
			if len(bodies) != 1 {
				t.Fatalf("provider requests=%d, want one", len(bodies))
			}
			body := <-bodies
			if tc.control {
				if value, ok := body["tools"]; ok && value != nil {
					t.Fatalf("control advertised tools: %v", value)
				}
				if value, ok := body["tool_choice"]; ok && value != nil {
					t.Fatalf("control advertised tool_choice: %v", value)
				}
			} else {
				names := map[string]bool{}
				for _, item := range body["tools"].([]any) {
					f := item.(map[string]any)["function"].(map[string]any)
					names[f["name"].(string)] = true
				}
				for _, name := range []string{"read_file", "write_file", "edit_file"} {
					if !names[name] {
						t.Fatalf("native tool %s missing", name)
					}
				}
			}
			if _, err := os.Stat(path); !os.IsNotExist(err) {
				t.Fatalf("unsolicited file action executed: %v", err)
			}
		})
	}
}
