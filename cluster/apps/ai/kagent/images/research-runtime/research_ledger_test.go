package agent

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestResearchReadingLedger(t *testing.T) {
	t.Run("Given indexed and read sources, when evidence overlaps, assert that the protected ledger distinguishes actual reading", func(t *testing.T) {
		ctx := newResearchTestContext()
		dir := t.TempDir()
		doc := map[string]any{"document_id": "doc_" + strings.Repeat("b", 64), "source_url": "https://example.com/read", "content_sha256": strings.Repeat("c", 64), "total_chars": 100}
		if err := researchRecordMetadata(ctx, doc, false); err != nil {
			t.Fatal(err)
		}
		second := map[string]any{"document_id": "doc_" + strings.Repeat("d", 64), "source_url": "https://example.com/indexed", "content_sha256": strings.Repeat("e", 64), "total_chars": 100}
		if err := researchRecordMetadata(ctx, second, false); err != nil {
			t.Fatal(err)
		}
		for i, span := range [][2]int{{0, 30}, {20, 40}} {
			p := map[string]any{}
			for k, v := range doc {
				p[k] = v
			}
			p["passage_id"] = "pass_" + strings.Repeat(string(rune('a'+i)), 64)
			p["start"] = span[0]
			p["end"] = span[1]
			if err := researchRecordMetadata(ctx, p, true); err != nil {
				t.Fatal(err)
			}
		}
		ledger := researchLedger(ctx)
		if ledger.PassageCount != 2 || len(ledger.Documents) != 2 || ledger.Documents[0].ReturnedChars != 40 || ledger.Documents[1].ReadingLevel != "indexed_only" {
			t.Fatalf("wrong ledger: %+v", ledger)
		}
		if err := saveResearchLedger(ctx, dir); err != nil {
			t.Fatal(err)
		}
		path := filepath.Join(dir, "research/reading-ledger.json")
		if err := os.WriteFile(path, []byte("model altered the workspace copy"), 0600); err != nil {
			t.Fatal(err)
		}
		if err := saveResearchLedger(ctx, dir); err != nil {
			t.Fatal(err)
		}
		data, err := os.ReadFile(path)
		if err != nil || !json.Valid(data) {
			t.Fatal("protected state did not rebuild the workspace ledger")
		}
		result, err := researchReviewedPayload(ctx, map[string]any{"gaps_to_review": []string{"The read source was never read"}})
		if err != nil {
			t.Fatal(err)
		}
		payload := researchPayload(result)
		if payload["trusted_session_reading_ledger"] == nil || payload["gaps_to_review"] == nil {
			t.Fatal("review lacks actual reading history and draft gaps")
		}
		selected, err := researchReportLedger(ledger, map[string]any{"coverage": []any{map[string]any{"document_id": doc["document_id"]}}}, map[string]any{})
		if err != nil || len(selected.Documents) != 1 {
			t.Fatal("report included unrelated session sources")
		}
		for _, path := range []string{"research/reading-ledger.json", "research/evidence/pass_abc.txt", "research/report-" + strings.Repeat("a", 64) + ".md"} {
			if !researchProtectedWrite(dir, path) {
				t.Fatalf("runtime artifact writable: %s", path)
			}
		}
		if researchProtectedWrite(dir, "research/draft.md") || researchProtectedWrite(dir, "research/progress.json") {
			t.Fatal("ordinary drafts were protected")
		}
		markdown, _ := researchAppendReadingInventory("Report", ledger)
		if !strings.Contains(markdown, "40/100") || !strings.Contains(markdown, "indexed_only") {
			t.Fatal("reading inventory was not computed into the report")
		}
	})
}
