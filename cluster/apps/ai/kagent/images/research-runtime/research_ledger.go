package agent

import (
	"cmp"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"

	adkagent "google.golang.org/adk/v2/agent"
	"google.golang.org/adk/v2/session"
)

const researchPassageMetaKey = "research:passage_metadata:"
const researchDocumentMetaKey = "research:document_metadata:"

type researchPassageMeta struct {
	DocumentID        string `json:"document_id"`
	PassageID         string `json:"passage_id"`
	SourceURL         string `json:"source_url"`
	ContentSHA256     string `json:"content_sha256"`
	Start             int    `json:"start"`
	End               int    `json:"end"`
	ExtractionQuality string `json:"extraction_quality,omitempty"`
	TotalChars        int    `json:"total_chars"`
}

type researchReadDocument struct {
	DocumentID        string   `json:"document_id"`
	SourceURL         string   `json:"source_url"`
	ContentSHA256     string   `json:"content_sha256"`
	ExtractionQuality string   `json:"extraction_quality,omitempty"`
	TotalChars        int      `json:"total_chars"`
	ReturnedChars     int      `json:"returned_chars"`
	PassageIDs        []string `json:"passage_ids"`
	Intervals         [][2]int `json:"intervals"`
	ReadingLevel      string   `json:"reading_level"`
}

type researchReadingLedger struct {
	SchemaVersion int                    `json:"schema_version"`
	Documents     []researchReadDocument `json:"documents"`
	PassageCount  int                    `json:"passage_count"`
}

func researchHexID(value, prefix string) bool {
	if !strings.HasPrefix(value, prefix) || len(value) != len(prefix)+64 {
		return false
	}
	_, err := hex.DecodeString(value[len(prefix):])
	return err == nil
}

func researchInt(value any) int {
	switch n := value.(type) {
	case int:
		return n
	case float64:
		if n == float64(int(n)) {
			return int(n)
		}
	}
	return -1
}

func researchRecordMetadata(ctx adkagent.Context, p map[string]any, passage bool) error {
	m := researchPassageMeta{}
	m.DocumentID, _ = p["document_id"].(string)
	m.PassageID, _ = p["passage_id"].(string)
	m.SourceURL, _ = p["source_url"].(string)
	m.ContentSHA256, _ = p["content_sha256"].(string)
	m.TotalChars = researchInt(p["total_chars"])
	m.ExtractionQuality, _ = p["extraction"].(string)
	if !researchHexID(m.DocumentID, "doc_") || !strings.HasPrefix(m.SourceURL, "http") || !researchHexID(m.ContentSHA256, "") || m.TotalChars < 0 {
		return nil
	}
	key := researchDocumentMetaKey + m.DocumentID
	if passage {
		m.Start = researchInt(p["start"])
		m.End = researchInt(p["end"])
		if !researchHexID(m.PassageID, "pass_") || m.Start < 0 || m.End < m.Start || m.End > m.TotalChars {
			return nil
		}
		key = researchPassageMetaKey + m.PassageID
	}
	encoded, err := json.Marshal(m)
	if err != nil {
		return err
	}
	// Each result owns a key, so parallel tool event deltas merge without loss.
	return ctx.State().Set(key, string(encoded))
}

func researchLedger(ctx adkagent.Context) researchReadingLedger {
	return researchLedgerFromState(ctx.State())
}

func researchLedgerFromState(state session.State) researchReadingLedger {
	docs := map[string]*researchReadDocument{}
	passages := []researchPassageMeta{}
	for key, value := range state.All() {
		if !strings.HasPrefix(key, researchDocumentMetaKey) && !strings.HasPrefix(key, researchPassageMetaKey) {
			continue
		}
		encoded, ok := value.(string)
		if !ok {
			continue
		}
		var m researchPassageMeta
		if json.Unmarshal([]byte(encoded), &m) != nil {
			continue
		}
		if _, ok := docs[m.DocumentID]; !ok {
			docs[m.DocumentID] = &researchReadDocument{DocumentID: m.DocumentID, SourceURL: m.SourceURL, ContentSHA256: m.ContentSHA256, TotalChars: m.TotalChars, PassageIDs: []string{}, Intervals: [][2]int{}}
		}
		if m.ExtractionQuality != "" {
			docs[m.DocumentID].ExtractionQuality = m.ExtractionQuality
		}
		if strings.HasPrefix(key, researchPassageMetaKey) {
			passages = append(passages, m)
		}
	}
	for _, m := range passages {
		d := docs[m.DocumentID]
		d.PassageIDs = append(d.PassageIDs, m.PassageID)
		d.Intervals = append(d.Intervals, [2]int{m.Start, m.End})
	}
	ledger := researchReadingLedger{SchemaVersion: 1, Documents: []researchReadDocument{}, PassageCount: len(passages)}
	for _, d := range docs {
		slices.Sort(d.PassageIDs)
		slices.SortFunc(d.Intervals, func(a, b [2]int) int {
			if a[0] == b[0] {
				return cmp.Compare(a[1], b[1])
			}
			return cmp.Compare(a[0], b[0])
		})
		merged := [][2]int{}
		for _, span := range d.Intervals {
			if len(merged) > 0 && span[0] <= merged[len(merged)-1][1] {
				if span[1] > merged[len(merged)-1][1] {
					merged[len(merged)-1][1] = span[1]
				}
			} else {
				merged = append(merged, span)
			}
		}
		d.Intervals = merged
		for _, span := range merged {
			d.ReturnedChars += span[1] - span[0]
		}
		d.ReadingLevel = "indexed_only"
		if d.ReturnedChars > 0 {
			d.ReadingLevel = "passages_returned"
		}
		ledger.Documents = append(ledger.Documents, *d)
	}
	slices.SortFunc(ledger.Documents, func(a, b researchReadDocument) int { return cmp.Compare(a.DocumentID, b.DocumentID) })
	return ledger
}

func saveResearchLedger(ctx adkagent.Context, workspace string) error {
	ledger := researchLedger(ctx)
	if len(ledger.Documents) == 0 {
		return nil
	}
	path := filepath.Join(workspace, "research/reading-ledger.json")
	if err := researchWorkspacePath(workspace, path); err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
		return err
	}
	encoded, err := json.MarshalIndent(ledger, "", "  ")
	if err != nil {
		return err
	}
	return writeResearchArtifact(path, encoded)
}

func researchReviewedPayload(ctx adkagent.Context, payload map[string]any) (map[string]any, error) {
	payload["trusted_session_reading_ledger"] = researchLedger(ctx)
	payload["reading_review_instructions"] = "Compare the draft's gaps and reading-history statements with this trusted session ledger. Distinguish passages actually returned from conclusions still needing verification. Consult the archived passages for their content."
	encoded, err := json.Marshal(payload)
	if err != nil {
		return nil, err
	}
	return map[string]any{"output": string(encoded)}, nil
}

func researchAppendReadingInventory(markdown string, ledger researchReadingLedger) (string, string) {
	if len(ledger.Documents) > 0 {
		var b strings.Builder
		b.WriteString(markdown)
		b.WriteString("\n<details>\n<summary>Session reading inventory</summary>\n\nComputed from protected session receipts for these sources. Counts describe returned text; remaining verification questions belong in the gaps above.\n\n")
		for _, d := range ledger.Documents {
			fmt.Fprintf(&b, "- <%s>: %d/%d characters returned in %d unique passages (%s).\n", strings.ReplaceAll(d.SourceURL, ">", "%3E"), d.ReturnedChars, d.TotalChars, len(d.PassageIDs), d.ReadingLevel)
		}
		b.WriteString("\nThe full versioned ledger and passage snapshots are saved in the session workspace under `research/`.\n\n</details>\n")
		markdown = b.String()
	}
	sum := sha256.Sum256([]byte(markdown))
	return markdown, hex.EncodeToString(sum[:])
}

func researchReportLedger(all researchReadingLedger, payload, report map[string]any) (researchReadingLedger, error) {
	relevant := map[string]bool{}
	if coverage, ok := payload["coverage"].([]any); ok {
		for _, item := range coverage {
			if m, ok := item.(map[string]any); ok {
				if id, ok := m["document_id"].(string); ok {
					relevant[id] = true
				}
			}
		}
	}
	requested := map[string]bool{}
	if ids, ok := report["reading_documents"].([]any); ok {
		for _, item := range ids {
			if id, ok := item.(string); ok {
				relevant[id] = true
				requested[id] = true
			}
		}
	}
	result := researchReadingLedger{SchemaVersion: 1, Documents: []researchReadDocument{}}
	for _, doc := range all.Documents {
		if relevant[doc.DocumentID] {
			result.Documents = append(result.Documents, doc)
			result.PassageCount += len(doc.PassageIDs)
			delete(requested, doc.DocumentID)
		}
	}
	if len(requested) > 0 {
		return result, fmt.Errorf("index the requested reading-inventory sources in this session before publication")
	}
	return result, nil
}

func researchProtectedWrite(workspace, path string) bool {
	if !filepath.IsAbs(path) {
		path = filepath.Join(workspace, path)
	}
	root := filepath.Clean(workspace)
	if resolved, err := filepath.EvalSymlinks(root); err == nil {
		root = resolved
	}
	target := filepath.Clean(path)
	if resolved, err := filepath.EvalSymlinks(target); err == nil {
		target = resolved
	}
	rel, err := filepath.Rel(root, target)
	if err != nil {
		return false
	}
	rel = filepath.ToSlash(rel)
	if rel == "research/brief.json" || rel == "research/reading-ledger.json" || rel == "research/latest-draft.json" || strings.HasPrefix(rel, "research/evidence/") {
		return true
	}
	if filepath.ToSlash(filepath.Dir(rel)) == "research" {
		base := filepath.Base(rel)
		for _, suffix := range []string{".md", ".json"} {
			if strings.HasSuffix(base, suffix) && (researchHexID(strings.TrimSuffix(base, suffix), "report-") || researchHexID(strings.TrimSuffix(base, suffix), "review-")) {
				return true
			}
		}
	}
	return false
}
