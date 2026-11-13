package agent

import (
	"context"
	"fmt"
	"strings"
	"testing"

	adkmodel "google.golang.org/adk/v2/model"
	"google.golang.org/adk/v2/session"
	"google.golang.org/adk/v2/session/compaction"
	"google.golang.org/genai"
)

func TestResearchSummaryFailureStillCompacts(t *testing.T) {
	t.Run("Given large tool results, when the optional LLM summary fails, assert that a bounded continuation preserves recovery references", func(t *testing.T) {
		original := strings.Repeat("large source text ", 40000)
		events := []*session.Event{{LLMResponse: adkmodel.LLMResponse{Content: genai.NewContentFromText("Original research question", genai.RoleUser)}}, {LLMResponse: adkmodel.LLMResponse{Content: genai.NewContentFromText(original, genai.RoleModel)}}}
		result, err := researchSummarize(t.Context(), researchFailingSummary{}, events)
		if err != nil || result.Content == nil {
			t.Fatalf("failed summary left context uncompacted: %v", err)
		}
		text := result.Content.Parts[0].Text
		if len(text) > 60000 || !strings.Contains(text, "Original research question") || !strings.Contains(text, "research/latest-draft.json") || events[1].Content.Parts[0].Text != original {
			t.Fatal("continuation lost recovery paths, exceeded its bound, or changed durable history")
		}
	})
}

type researchFailingSummary struct{}

func (researchFailingSummary) SummarizeEvents(_ context.Context, events []*session.Event) (compaction.SummarizeResult, error) {
	if len(events[0].Content.Parts[0].Text) > 60000 {
		panic("unbounded summarizer input")
	}
	return compaction.SummarizeResult{}, fmt.Errorf("fixture summary timeout")
}

func TestResearchSummaryRetainsWorkspaceFindings(t *testing.T) {
	t.Run("Given native file reads and completed notes, when context is summarized, assert that their substantive results survive", func(t *testing.T) {
		text := "passage metadata " + strings.Repeat("middle ", 1000) + "DECISIVE_SAVED_FINDING"
		events := []*session.Event{{LLMResponse: adkmodel.LLMResponse{Content: &genai.Content{Role: "user", Parts: []*genai.Part{{FunctionResponse: &genai.FunctionResponse{Name: "read_file", Response: map[string]any{"result": text}}}}}}}}
		note := researchSummaryJournal(events)
		if !strings.Contains(note, "DECISIVE_SAVED_FINDING") || !strings.Contains(note, "passage metadata") || len(note) > 60000 {
			t.Fatal("workspace findings were omitted or unbounded")
		}
		if events[0].Content.Parts[0].FunctionResponse.Response["result"] != text {
			t.Fatal("durable evidence changed")
		}
	})
}
