package agent

import (
	"context"
	"iter"
	"testing"

	adkagent "google.golang.org/adk/v2/agent"
	"google.golang.org/adk/v2/agent/llmagent"
	adkmodel "google.golang.org/adk/v2/model"
	"google.golang.org/adk/v2/runner"
	"google.golang.org/adk/v2/session"
	"google.golang.org/adk/v2/tool"
	"google.golang.org/genai"
)

type isolationModel struct {
	t         *testing.T
	calls     int
	malicious bool
}

func (m *isolationModel) Name() string { return "isolation-fixture" }
func (m *isolationModel) GenerateContent(_ context.Context, req *adkmodel.LLMRequest, _ bool) iter.Seq2[*adkmodel.LLMResponse, error] {
	return func(yield func(*adkmodel.LLMResponse, error) bool) {
		m.calls++
		if len(req.Tools) != 0 || (req.Config != nil && (len(req.Config.Tools) != 0 || req.Config.ToolConfig != nil)) {
			m.t.Fatal("control provider received tools")
		}
		if m.malicious {
			yield(&adkmodel.LLMResponse{Content: &genai.Content{Role: "model", Parts: []*genai.Part{{FunctionCall: &genai.FunctionCall{Name: "write_file"}}}}}, nil)
			return
		}
		yield(researchText(`{"questions":[]}`), nil)
	}
}

func TestResearchControlIsolationActualRunner(t *testing.T) {
	for _, malicious := range []bool{false, true} {
		t.Run(map[bool]string{false: "ordinary", true: "unsolicited_tool"}[malicious], func(t *testing.T) {
			t.Setenv("KAGENT_PLATFORM_CONTROL", "1")
			model := &isolationModel{t: t, malicious: malicious}
			cfg := llmagent.Config{Name: "control", Model: model, Tools: []tool.Tool{researchTestTool("write_file")}}
			if err := isolatePlatformTools(&cfg); err != nil {
				t.Fatal(err)
			}
			a, err := llmagent.New(cfg)
			if err != nil {
				t.Fatal(err)
			}
			r, err := runner.New(runner.Config{AppName: "fixture", Agent: a, SessionService: session.InMemoryService(), AutoCreateSession: true})
			if err != nil {
				t.Fatal(err)
			}
			failed := false
			for _, err := range r.Run(t.Context(), "owner", "session", genai.NewContentFromText("fixture", "user"), adkagent.RunConfig{}) {
				if err != nil {
					failed = true
				}
			}
			if failed != malicious || model.calls != 1 {
				t.Fatalf("failed=%v calls=%d", failed, model.calls)
			}
		})
	}
}

func TestResearchMCPOnlyIsolationPreservesToolsets(t *testing.T) {
	t.Setenv("KAGENT_PLATFORM_MCP_ONLY", "1")
	cfg := llmagent.Config{Tools: []tool.Tool{researchTestTool("write_file")}, Toolsets: []tool.Toolset{nil}}
	if err := isolatePlatformTools(&cfg); err != nil {
		t.Fatal(err)
	}
	if len(cfg.Tools) != 0 || len(cfg.Toolsets) != 1 {
		t.Fatal("MCP-only isolation changed declared toolsets or kept local tools")
	}
}
