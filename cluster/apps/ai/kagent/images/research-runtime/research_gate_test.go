package agent

import (
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"iter"
	"os"
	"path/filepath"
	"strings"
	"testing"

	adkagent "google.golang.org/adk/v2/agent"
	adkmodel "google.golang.org/adk/v2/model"
	"google.golang.org/adk/v2/session"
	"google.golang.org/adk/v2/tool"
	"google.golang.org/genai"
)

func TestResearchPublicationGate(t *testing.T) {
	t.Run("Given a research metadata or review attempt, when it is the first tool, assert that completion requires validation", func(t *testing.T) {
		for _, name := range []string{"lookup_doi", "prepare_research_review", "validate_research_report"} {
			ctx := newResearchTestContext()
			if _, err := researchBeforeTool(ctx, researchTestTool(name), nil); err != nil {
				t.Fatal(err)
			}
			result, err := researchAfterModel(ctx, researchText("Unsupported completion"), nil)
			if err != nil || result == nil || !strings.Contains(result.Content.Parts[0].Text, "incomplete") {
				t.Fatalf("first tool %s bypassed validation", name)
			}
		}
	})
	t.Run("Given unavailable evidence, when a reviewed partial report has no claims, assert that its gaps can be delivered", func(t *testing.T) {
		ctx := newResearchTestContext()
		if _, err := researchBeforeTool(ctx, researchTestTool("open_document"), nil); err != nil || ctx.state[researchActiveKey] != "invocation" {
			t.Fatal("research attempt was not recorded")
		}
		packet := strings.Repeat("d", 64)
		ctx.state["research:review:"+packet] = true
		markdown := "Partial report: the public source could not be accessed."
		hash := fmt.Sprintf("%x", sha256.Sum256([]byte(markdown)))
		result, err := researchTestAfterTool(t, ctx, researchTestTool("validate_research_report"), map[string]any{"report": map[string]any{"status": "partial"}}, map[string]any{"valid": true, "claim_count": float64(0), "review_packet_id": packet, "used_passage_ids": []any{}, "markdown": markdown, "report_sha256": hash}, nil)
		if err != nil || result["valid"] != true || ctx.state[researchApprovedKey] != "invocation" {
			t.Fatalf("partial report blocked: %v %v", result, err)
		}
	})
	t.Run("Given a cited report, when its review step is bypassed, assert that publication is denied", func(t *testing.T) {
		ctx := newResearchTestContext()
		id := "pass_" + strings.Repeat("a", 64)
		ctx.state[researchReceiptsKey+":"+id] = true
		result, err := researchTestAfterTool(t, ctx, researchTestTool("validate_research_report"), nil, map[string]any{"valid": true, "review_packet_id": strings.Repeat("c", 64), "used_passage_ids": []any{id}}, nil)
		if err != nil || result["isError"] != true || !strings.Contains(result["error"].(string), "review packet") {
			t.Fatal("review bypass accepted")
		}
	})

	t.Run("Given unfinished research, when a new invocation resumes it, assert that validation still guards completion", func(t *testing.T) {
		ctx := newResearchTestContext()
		ctx.state[researchActiveKey] = "older-invocation"
		if _, err := researchBeforeModel(ctx, &adkmodel.LLMRequest{}); err != nil {
			t.Fatal(err)
		}
		result, err := researchAfterModel(ctx, researchText("Unsupported completion"), nil)
		if err != nil || result == nil || !strings.Contains(result.Content.Parts[0].Text, "incomplete") {
			t.Fatal("resume bypassed publication gate")
		}
	})
	t.Run("Given a previous artifact, when its complete replacement is saved, assert that the version is intact", func(t *testing.T) {
		path := filepath.Join(t.TempDir(), "report.md")
		if err := writeResearchArtifact(path, []byte("old")); err != nil {
			t.Fatal(err)
		}
		if err := writeResearchArtifact(path, []byte("complete new report")); err != nil {
			t.Fatal(err)
		}
		result, err := os.ReadFile(path)
		if err != nil || string(result) != "complete new report" {
			t.Fatal("artifact was not replaced intact")
		}
	})

	t.Run("Given a fresh workspace, when a progress file is first written, assert that lazy creation is allowed", func(t *testing.T) {
		workspace := filepath.Join(t.TempDir(), "workspace")
		if err := researchWorkspacePath(workspace, "research/progress.json"); err != nil {
			t.Fatal(err)
		}
		if err := os.Symlink(t.TempDir(), filepath.Join(workspace, "escape")); err != nil {
			t.Fatal(err)
		}
		if err := researchWorkspacePath(workspace, "escape/secret"); err == nil {
			t.Fatal("symlink escape accepted")
		}
	})

	t.Run("Given an investigation, when the model returns an unvalidated report, assert that completion is withheld", func(t *testing.T) {
		ctx := newResearchTestContext()
		ctx.state[researchActiveKey] = "invocation"
		result, err := researchAfterModel(ctx, researchText("Here are the unsupported findings"), nil)
		if err != nil || result == nil || !strings.Contains(result.Content.Parts[0].Text, "incomplete") {
			t.Fatalf("unvalidated report escaped: result=%v error=%v", result, err)
		}
	})
	t.Run("Given a validated report, when another model call is prepared, assert that the exact rendered report is delivered", func(t *testing.T) {
		ctx := newResearchTestContext()
		ctx.state[researchApprovedKey] = "invocation"
		ctx.state[researchReportKey] = "Exact report [source](https://example.com)"
		result, err := researchBeforeModel(ctx, &adkmodel.LLMRequest{})
		if err != nil || result.Content.Parts[0].Text != ctx.state[researchReportKey] {
			t.Fatalf("rendered report changed: %v %v", result, err)
		}
	})
	t.Run("Given a streamed tool call, when generation stops at its token allowance, assert that no function executes", func(t *testing.T) {
		ctx := newResearchTestContext()
		response := &adkmodel.LLMResponse{FinishReason: genai.FinishReasonMaxTokens, Content: &genai.Content{Parts: []*genai.Part{{FunctionCall: &genai.FunctionCall{Name: "write_file"}}}}}
		result, err := researchAfterModel(ctx, response, nil)
		if err != nil || result == nil {
			t.Fatalf("missing truncation response: %v", err)
		}
		for _, p := range result.Content.Parts {
			if p.FunctionCall != nil {
				t.Fatal("truncated call escaped")
			}
		}
	})
	t.Run("Given another session, when its report references a passage it has not read, assert that publication is denied", func(t *testing.T) {
		ctx := newResearchTestContext()
		packet := strings.Repeat("b", 64)
		ctx.state["research:review:"+packet] = true
		result, err := researchTestAfterTool(t, ctx, researchTestTool("validate_research_report"), nil, map[string]any{"valid": true, "review_packet_id": packet, "used_passage_ids": []any{"pass_" + strings.Repeat("a", 64)}}, nil)
		if err != nil || result["isError"] != true {
			t.Fatalf("foreign passage accepted: %v %v", result, err)
		}
	})
	t.Run("Given a retrieved passage, when the tool completes, assert that a session receipt survives the next callback", func(t *testing.T) {
		ctx := newResearchTestContext()
		id := "pass_" + strings.Repeat("a", 64)
		payload, _ := json.Marshal(map[string]any{"passage_id": id})
		_, err := researchTestAfterTool(t, ctx, researchTestTool("read_document"), nil, map[string]any{"output": string(payload)}, nil)
		if err != nil || ctx.state[researchReceiptsKey+":"+id] != true {
			t.Fatalf("receipt missing: %v", err)
		}
		other := newResearchTestContext()
		if other.state[researchReceiptsKey+":"+id] != nil {
			t.Fatal("receipt leaked across sessions")
		}
	})
	t.Run("Given the protected runtime state, when a file tool targets its database, assert that dispatch is denied", func(t *testing.T) {
		result, err := researchBeforeTool(newResearchTestContext(), researchTestTool("write_file"), map[string]any{"file_path": "/data/state.db", "content": "overwrite"})
		if err != nil || result["isError"] != true {
			t.Fatalf("private state reachable: %v %v", result, err)
		}
	})
	t.Run("Given an ordinary greeting, when no investigation has started, assert that the reply remains available", func(t *testing.T) {
		result, err := researchAfterModel(newResearchTestContext(), researchText("Hello"), nil)
		if err != nil || result != nil {
			t.Fatalf("greeting gated: %v %v", result, err)
		}
	})
}

type researchTestState map[string]any

func (s researchTestState) Get(k string) (any, error) {
	v, ok := s[k]
	if !ok {
		return nil, fmt.Errorf("missing state")
	}
	return v, nil
}
func (s researchTestState) Set(k string, v any) error { s[k] = v; return nil }
func (s researchTestState) All() iter.Seq2[string, any] {
	return func(yield func(string, any) bool) {
		for k, v := range s {
			if !yield(k, v) {
				return
			}
		}
	}
}

type researchTestContext struct {
	adkagent.Context
	state researchTestState
}

func (c *researchTestContext) Session() session.Session    { return nil }
func (c *researchTestContext) State() session.State        { return c.state }
func (c *researchTestContext) InvocationID() string        { return "invocation" }
func (c *researchTestContext) UserContent() *genai.Content { return nil }
func (c *researchTestContext) Value(any) any               { return nil }
func newResearchTestContext() *researchTestContext {
	return &researchTestContext{state: researchTestState{}}
}

type researchTestTool string

func (t researchTestTool) Name() string        { return string(t) }
func (t researchTestTool) Description() string { return string(t) }
func (t researchTestTool) IsLongRunning() bool { return false }

func researchTestAfterTool(t *testing.T, ctx adkagent.Context, tool tool.Tool, args, result map[string]any, err error) (map[string]any, error) {
	t.Helper()
	return researchAfterToolInWorkspace(ctx, tool, args, result, err, t.TempDir())
}
