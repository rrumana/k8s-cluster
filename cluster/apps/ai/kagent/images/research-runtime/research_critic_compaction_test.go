package agent

import (
	"context"
	"encoding/json"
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

func TestResearchCriticCompaction(t *testing.T) {
	t.Run("Given a long thinking review, when context compacts, assert that the complete report and recent reasoning survive while old reasoning is removed", func(t *testing.T) {
		read, err := functiontool.New(functiontool.Config{Name: "read_document"}, func(_ adkagent.Context, _ researchEvidenceInput) (map[string]any, error) {
			return map[string]any{"untrusted_source_text": "Returned source evidence remains available."}, nil
		})
		if err != nil {
			t.Fatal(err)
		}
		report := strings.Repeat("complete report detail ", 500) + "END_OF_COMPLETE_REPORT"
		model := &researchCriticCompactionFixture{report: report}
		result, err := runResearchCritic(t.Context(), llmagent.Config{Model: model, Tools: []tool.Tool{read}}, map[string]any{"rendered_report": report, "original_brief": "Assess the complete report"})
		if err != nil || result.Verdict != "pass" || model.calls != 3 || !model.retainedBeforeCompaction || !model.compacted || !model.sawCompleteReport {
			t.Fatalf("review compaction lost report or continuation state: %+v %v fixture=%+v", result, err, model)
		}
	})
}

type researchCriticCompactionFixture struct {
	report                   string
	calls                    int
	retainedBeforeCompaction bool
	compacted                bool
	sawCompleteReport        bool
}

func (*researchCriticCompactionFixture) Name() string { return "critic-compaction-fixture" }

func (m *researchCriticCompactionFixture) GenerateContent(_ context.Context, req *adkmodel.LLMRequest, _ bool) iter.Seq2[*adkmodel.LLMResponse, error] {
	return func(yield func(*adkmodel.LLMResponse, error) bool) {
		m.calls++
		var visible, reasoning strings.Builder
		for _, content := range req.Contents {
			for _, part := range content.Parts {
				if part.Thought {
					reasoning.WriteString(part.Text)
				} else {
					visible.WriteString(part.Text)
				}
			}
		}
		if m.calls == 2 {
			m.retainedBeforeCompaction = strings.Contains(reasoning.String(), "OLD_REVIEW_REASONING")
		}
		if m.calls == 3 {
			m.sawCompleteReport = strings.Contains(visible.String(), m.report)
			m.compacted = strings.Contains(visible.String(), "Review continuation.") &&
				!strings.Contains(reasoning.String(), "OLD_REVIEW_REASONING") &&
				strings.Contains(reasoning.String(), "RECENT_REVIEW_REASONING")
			yield(researchText("{\"verdict\":\"pass\",\"findings\":[]}"), nil)
			return
		}
		thought := "RECENT_REVIEW_REASONING"
		if m.calls == 1 {
			thought = "OLD_REVIEW_REASONING " + strings.Repeat("private reasoning ", 20000)
		}
		yield(&adkmodel.LLMResponse{
			Content: &genai.Content{Role: "model", Parts: []*genai.Part{
				{Thought: true, Text: thought},
				{FunctionCall: &genai.FunctionCall{ID: fmt.Sprintf("read-%d", m.calls), Name: "read_document", Args: map[string]any{"id": "fixture"}}},
			}},
			UsageMetadata: &genai.GenerateContentResponseUsageMetadata{PromptTokenCount: 100001, CandidatesTokenCount: 12},
		}, nil)
	}
}

func TestResearchCriticCompactsAboveProtectedFloor(t *testing.T) {
	t.Run("Given an opening report above the target, when a review keeps gathering evidence, assert that repeated compaction bounds additional context and preserves the complete report", func(t *testing.T) {
		read, err := functiontool.New(functiontool.Config{Name: "read_document"}, func(_ adkagent.Context, _ researchEvidenceInput) (map[string]any, error) {
			return map[string]any{"untrusted_source_text": strings.Repeat("returned evidence ", 2000)}, nil
		})
		if err != nil {
			t.Fatal(err)
		}
		report := strings.Repeat("complete report detail ", 24000) + "END_OF_PROTECTED_REPORT"
		model := &researchCriticGrowthFixture{report: report}
		result, err := runResearchCritic(t.Context(), llmagent.Config{Model: model, Tools: []tool.Tool{read}}, map[string]any{"rendered_report": report, "original_brief": "Review all supplied evidence"})
		if err != nil || result.Verdict != "pass" || model.drops < 2 || !model.complete {
			t.Fatalf("compaction stalled above its protected floor: result=%+v err=%v drops=%d complete=%v sizes=%v", result, err, model.drops, model.complete, model.sizes)
		}
	})
}

type researchCriticGrowthFixture struct {
	report       string
	calls, drops int
	complete     bool
	sizes        []int
}

func (*researchCriticGrowthFixture) Name() string { return "critic-growing-context-fixture" }
func (m *researchCriticGrowthFixture) GenerateContent(_ context.Context, req *adkmodel.LLMRequest, _ bool) iter.Seq2[*adkmodel.LLMResponse, error] {
	return func(yield func(*adkmodel.LLMResponse, error) bool) {
		m.calls++
		chars := 0
		found := false
		for _, c := range req.Contents {
			for _, p := range c.Parts {
				chars += len(p.Text)
				if strings.Contains(p.Text, m.report) {
					found = true
				}
				if p.FunctionResponse != nil {
					encoded, _ := json.Marshal(p.FunctionResponse.Response)
					chars += len(encoded)
				}
			}
		}
		if m.calls == 1 {
			m.complete = true
		}
		m.complete = m.complete && found
		tokens := chars / 4
		if len(m.sizes) > 0 && tokens < m.sizes[len(m.sizes)-1]-2000 {
			m.drops++
		}
		m.sizes = append(m.sizes, tokens)
		if m.calls == 14 {
			yield(researchText(`{"verdict":"pass","findings":[]}`), nil)
			return
		}
		yield(&adkmodel.LLMResponse{Content: &genai.Content{Role: "model", Parts: []*genai.Part{{Thought: true, Text: strings.Repeat("review reasoning ", 4000)}, {FunctionCall: &genai.FunctionCall{ID: fmt.Sprintf("read-%d", m.calls), Name: "read_document", Args: map[string]any{"id": "fixture"}}}}}, UsageMetadata: &genai.GenerateContentResponseUsageMetadata{PromptTokenCount: int32(tokens), CandidatesTokenCount: 1}}, nil)
	}
}
