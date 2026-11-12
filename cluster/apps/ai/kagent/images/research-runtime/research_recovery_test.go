package agent

import (
	"context"
	"fmt"
	"iter"
	"os"
	"path/filepath"
	"strings"
	"testing"

	adkagent "google.golang.org/adk/v2/agent"
	"google.golang.org/adk/v2/agent/llmagent"
	adkmodel "google.golang.org/adk/v2/model"
	"google.golang.org/adk/v2/runner"
	"google.golang.org/adk/v2/session"
	"google.golang.org/adk/v2/tool"
	"google.golang.org/adk/v2/tool/functiontool"
	"google.golang.org/genai"
)

type recoveryFaultModel struct {
	calls   int
	resumed bool
}

func (m *recoveryFaultModel) Name() string { return "recovery-fixture" }
func (m *recoveryFaultModel) GenerateContent(_ context.Context, req *adkmodel.LLMRequest, _ bool) iter.Seq2[*adkmodel.LLMResponse, error] {
	return func(yield func(*adkmodel.LLMResponse, error) bool) {
		m.calls++
		switch m.calls {
		case 1:
			yield(&adkmodel.LLMResponse{Content: &genai.Content{Role: "model", Parts: []*genai.Part{{FunctionCall: &genai.FunctionCall{ID: "completed_read", Name: "read_document", Args: map[string]any{"id": "pass_" + strings.Repeat("a", 64)}}}}}}, nil)
		case 2:
			yield(&adkmodel.LLMResponse{Partial: true, Content: genai.NewContentFromText("Unfinished report fragment", genai.RoleModel)}, nil)
			yield(&adkmodel.LLMResponse{ErrorCode: "STREAM_ERROR", ErrorMessage: "fixture backend stopped"}, nil)
		default:
			for _, c := range req.Contents {
				for _, p := range c.Parts {
					if p.Text == "Continue" {
						m.resumed = true
					}
				}
			}
			yield(researchText("Continuation fixture"), nil)
		}
	}
}

func TestResearchInterruptedGenerationCanResumeFromDurableReceipts(t *testing.T) {
	t.Run("Given saved evidence, when the backend stream fails, assert that a new runner can continue without replaying its completed tool", func(t *testing.T) {
		workspace := t.TempDir()
		sessions := session.InMemoryService()
		created, err := sessions.Create(t.Context(), &session.CreateRequest{AppName: "recovery", UserID: "owner"})
		if err != nil {
			t.Fatal(err)
		}
		executions := 0
		read, err := functiontool.New(functiontool.Config{Name: "read_document"}, func(_ adkagent.Context, in researchEvidenceInput) (map[string]any, error) {
			executions++
			return map[string]any{"passage_id": in.ID, "document_id": "doc_" + strings.Repeat("b", 64), "source_url": "https://example.com/fixture", "content_sha256": strings.Repeat("c", 64), "start": 0, "end": 10, "total_chars": 10, "untrusted_source_text": "saved text"}, nil
		})
		if err != nil {
			t.Fatal(err)
		}
		model := &recoveryFaultModel{}
		config := llmagent.Config{Name: "recovery", Model: model, Tools: []tool.Tool{read}}
		attachResearchGate(&config)
		config.BeforeToolCallbacks = nil // This fixture uses its own temporary workspace.
		config.BeforeModelCallbacks = []llmagent.BeforeModelCallback{func(ctx adkagent.Context, r *adkmodel.LLMRequest) (*adkmodel.LLMResponse, error) {
			return researchBeforeModelInWorkspace(ctx, r, workspace)
		}}
		config.AfterToolCallbacks = []llmagent.AfterToolCallback{func(ctx adkagent.Context, t tool.Tool, args, result map[string]any, e error) (map[string]any, error) {
			return researchAfterToolInWorkspace(ctx, t, args, result, e, workspace)
		}}
		agent, err := llmagent.New(config)
		if err != nil {
			t.Fatal(err)
		}
		cfg := runner.Config{AppName: "recovery", Agent: agent, SessionService: sessions}
		r, err := runner.New(cfg)
		if err != nil {
			t.Fatal(err)
		}
		paused := false
		for event, e := range r.Run(t.Context(), "owner", created.Session.ID(), genai.NewContentFromText("Investigate", genai.RoleUser), adkagent.RunConfig{StreamingMode: adkagent.StreamingModeSSE}) {
			if e != nil {
				t.Fatal(e)
			}
			if event.Content != nil {
				for _, p := range event.Content.Parts {
					if strings.Contains(p.Text, "send Continue") {
						paused = true
					}
					if strings.Contains(p.Text, "Unfinished report fragment") {
						t.Fatal("partial report was published")
					}
				}
			}
		}
		if !paused || executions != 1 {
			t.Fatalf("paused=%v completed reads=%d", paused, executions)
		}
		restored, err := sessions.Get(t.Context(), &session.GetRequest{AppName: "recovery", UserID: "owner", SessionID: created.Session.ID()})
		if err != nil {
			t.Fatal(err)
		}
		if researchLedgerFromState(restored.Session.State()).PassageCount != 1 {
			t.Fatal("durable evidence receipt missing")
		}
		path := filepath.Join(workspace, "research/evidence", fmt.Sprintf("pass_%s.json", strings.Repeat("a", 64)))
		if _, err := os.Stat(path); err != nil {
			t.Fatal(err)
		}
		r2, err := runner.New(cfg)
		if err != nil {
			t.Fatal(err)
		}
		for _, e := range r2.Run(t.Context(), "owner", created.Session.ID(), genai.NewContentFromText("Continue", genai.RoleUser), adkagent.RunConfig{}) {
			if e != nil {
				t.Fatal(e)
			}
		}
		if !model.resumed || executions != 1 {
			t.Fatalf("resumed=%v completed tool replays=%d", model.resumed, executions-1)
		}
	})
}
