package agent

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"iter"
	"strings"
	"testing"

	adkagent "google.golang.org/adk/v2/agent"
	"google.golang.org/adk/v2/agent/llmagent"
	adkmodel "google.golang.org/adk/v2/model"
	"google.golang.org/adk/v2/tool"
	"google.golang.org/adk/v2/tool/functiontool"
	"google.golang.org/genai"
)

func TestResearchSeparateCritic(t *testing.T) {
	t.Run("Given a passing review, when its result reaches the writer, assert that the next step is publication and the status is complete", func(t *testing.T) {
		ctx := newResearchTestContext()
		packet := strings.Repeat("b", 64)
		stored := `{"verdict":"pass","findings":[{"severity":"advisory","location":"format","issue":"OPTIONAL_POLISH","evidence":"unchanged facts","next_action":"optional wording tweak"}]}`
		ctx.state[researchCriticKey+packet] = stored
		result, err := researchCriticCallback(llmagent.Config{})(ctx, researchTestTool("prepare_research_review"), nil, map[string]any{"review_packet_id": packet, "claims_to_review": []any{}, "status": "structural preflight passed; semantic review pending"}, nil)
		payload := researchPayload(result)
		if err != nil || payload["next_action"] != "validate_research_report" || !strings.Contains(fmt.Sprint(payload["status"]), "review passed") || strings.Contains(fmt.Sprint(payload["status"]), "pending") || ctx.state[researchApprovedKey] != nil {
			t.Fatalf("passing review did not hand off to citation validation: %v %v", result, err)
		}
		feedback, _ := json.Marshal(payload["critic_review"])
		if strings.Contains(string(feedback), "OPTIONAL_POLISH") || ctx.state[researchCriticKey+packet] != stored {
			t.Fatal("optional polish leaked into the handoff or the full audit record was changed")
		}
	})
	t.Run("Given blocking and advisory findings, when revision is requested, assert that the writer receives the material correction", func(t *testing.T) {
		ctx := newResearchTestContext()
		packet := strings.Repeat("e", 64)
		stored := `{"verdict":"revise","findings":[{"severity":"blocking","location":"conclusion","issue":"MATERIAL_CORRECTION","evidence":"contradiction","next_action":"qualify the claim"},{"severity":"advisory","location":"format","issue":"OPTIONAL_POLISH","evidence":"unchanged facts","next_action":"optional wording tweak"}]}`
		ctx.state[researchCriticKey+packet] = stored
		result, err := researchCriticCallback(llmagent.Config{})(ctx, researchTestTool("prepare_research_review"), nil, map[string]any{"review_packet_id": packet, "claims_to_review": []any{}}, nil)
		feedback, _ := json.Marshal(researchPayload(result)["critic_review"])
		if err != nil || !strings.Contains(string(feedback), "MATERIAL_CORRECTION") || strings.Contains(string(feedback), "OPTIONAL_POLISH") || ctx.state[researchCriticKey+packet] != stored {
			t.Fatalf("revision feedback did not preserve the blocker and full audit record: %s %v", feedback, err)
		}
	})
	t.Run("Given a rendered report, when a separate critic checks another passage, assert that it can reject the synthesis", func(t *testing.T) {
		readCount := 0
		read, err := functiontool.New(functiontool.Config{Name: "read_document"}, func(_ adkagent.Context, _ researchEvidenceInput) (map[string]any, error) {
			readCount++
			return map[string]any{"untrusted_source_text": "The appendix contradicts the general conclusion."}, nil
		})
		if err != nil {
			t.Fatal(err)
		}
		model := &researchCriticFixture{}
		packet := map[string]any{"rendered_report": "Overgeneralized synthesis", "original_brief": "Compare real serving conditions", "review_instructions": "WRITER_WORKFLOW_ONLY: publish the report", "reading_review_instructions": "WRITER_WORKFLOW_ONLY: consult workspace files", "status": "WRITER_WORKFLOW_ONLY: preflight"}
		result, err := runResearchCritic(t.Context(), llmagent.Config{Model: model, Tools: []tool.Tool{read}}, packet)
		if err != nil || result.Verdict != "revise" || readCount != 1 || !model.sawReport || !model.sawCounterevidence || model.sawWriterWorkflow || model.outputLimit != 16384 || packet["status"] != "WRITER_WORKFLOW_ONLY: preflight" {
			t.Fatalf("separate review did not inspect the report and counterevidence: %+v %v reads=%d", result, err, readCount)
		}
	})
	t.Run("Given a review interrupted after reading evidence, when it fails, assert that completed token and tool usage remain available", func(t *testing.T) {
		read, err := functiontool.New(functiontool.Config{Name: "read_document"}, func(_ adkagent.Context, _ researchEvidenceInput) (map[string]any, error) {
			return map[string]any{"text": "source evidence"}, nil
		})
		if err != nil {
			t.Fatal(err)
		}
		result, err := runResearchCritic(t.Context(), llmagent.Config{Model: &researchCriticFixture{failAfterRead: true}, Tools: []tool.Tool{read}}, map[string]any{"rendered_report": "draft"})
		if err == nil || result.InputTokens != 17 || result.OutputTokens != 3 || result.ToolCalls != 1 || result.Verdict == "pass" {
			t.Fatalf("failed review lost usage or approved the draft: %+v %v", result, err)
		}
	})
	t.Run("Given only the writer's approval, when publication is requested, assert that a critic approval of the exact draft is required", func(t *testing.T) {
		t.Setenv("KAGENT_RESEARCH_CRITIC", "1")
		ctx := newResearchTestContext()
		packet := strings.Repeat("a", 64)
		ctx.state["research:review:"+packet] = true
		for _, stored := range []string{"", `{"verdict":"revise","findings":[]}`} {
			ctx.state[researchCriticKey+packet] = stored
			result, err := researchTestAfterTool(t, ctx, researchTestTool("validate_research_report"), nil, map[string]any{"valid": true, "review_packet_id": packet}, nil)
			if err != nil || result["isError"] != true || !strings.Contains(fmt.Sprint(result["error"]), "separate research critic") || ctx.state[researchApprovedKey] != nil {
				t.Fatalf("critic rejection did not block publication: %v %v", result, err)
			}
		}
	})
	t.Run("Given a critic verdict, when it disagrees with its findings, assert that approval is rejected", func(t *testing.T) {
		for _, text := range []string{`{"verdict":"revise","findings":[]}`, `{"verdict":"pass","findings":[{"severity":"blocking","location":"summary","issue":"wrong","evidence":"calculation","next_action":"fix"}]}`, `{"verdict":"unknown"}`} {
			if _, err := parseResearchCritic(text); err == nil {
				t.Fatal("invalid critic approval accepted")
			}
		}
		if _, err := parseResearchCritic(`{"verdict":"pass","findings":[]}`); err != nil {
			t.Fatal(err)
		}
	})
}

type researchCriticFixture struct {
	calls              int
	sawReport          bool
	sawCounterevidence bool
	sawWriterWorkflow  bool
	outputLimit        int32
	failAfterRead      bool
}

func (*researchCriticFixture) Name() string { return "critic-fixture" }
func (m *researchCriticFixture) GenerateContent(_ context.Context, req *adkmodel.LLMRequest, _ bool) iter.Seq2[*adkmodel.LLMResponse, error] {
	return func(yield func(*adkmodel.LLMResponse, error) bool) {
		m.calls++
		if req.Config != nil {
			m.outputLimit = req.Config.MaxOutputTokens
		}
		for _, content := range req.Contents {
			for _, part := range content.Parts {
				m.sawReport = m.sawReport || strings.Contains(part.Text, "Overgeneralized synthesis")
				m.sawWriterWorkflow = m.sawWriterWorkflow || strings.Contains(part.Text, "WRITER_WORKFLOW_ONLY")
				m.sawCounterevidence = m.sawCounterevidence || (part.FunctionResponse != nil && strings.Contains(fmt.Sprint(part.FunctionResponse.Response), "contradicts"))
			}
		}
		if m.calls == 1 {
			yield(&adkmodel.LLMResponse{Content: &genai.Content{Role: "model", Parts: []*genai.Part{{FunctionCall: &genai.FunctionCall{ID: "check", Name: "read_document", Args: map[string]any{"id": "fixture"}}}}}, UsageMetadata: &genai.GenerateContentResponseUsageMetadata{PromptTokenCount: 17, CandidatesTokenCount: 3}}, nil)
			return
		}
		if m.failAfterRead {
			yield(nil, errors.New("fixture serving interruption"))
			return
		}
		yield(researchText(`{"verdict":"revise","findings":[{"severity":"blocking","location":"summary","issue":"Overgeneralizes the experiment","evidence":"The appendix contradicts it","next_action":"Narrow the conclusion"}]}`), nil)
	}
}
