package agent

import (
	"context"
	"fmt"
	"iter"
	"strconv"
	"strings"
	"testing"

	adkagent "google.golang.org/adk/v2/agent"
	"google.golang.org/adk/v2/agent/llmagent"
	adkmodel "google.golang.org/adk/v2/model"
	"google.golang.org/adk/v2/runner"
	"google.golang.org/adk/v2/session"
	"google.golang.org/adk/v2/session/compaction"
	"google.golang.org/adk/v2/tool"
	"google.golang.org/adk/v2/tool/functiontool"
	"google.golang.org/genai"
)

func TestResearchReceiptsSurviveContinuousCompaction(t *testing.T) {
	t.Run("Given one long investigation, when multiple compactions run, assert that evidence receipts survive a new runner", func(t *testing.T) {
		ctx := t.Context()
		workspace := t.TempDir()
		sessions := session.InMemoryService()
		created, err := sessions.Create(ctx, &session.CreateRequest{AppName: "research-test", UserID: "owner"})
		if err != nil {
			t.Fatal(err)
		}
		read, err := functiontool.New(functiontool.Config{Name: "read_document"}, func(_ adkagent.Context, in researchEvidenceInput) (map[string]any, error) {
			n, _ := strconv.ParseInt(in.ID[len(in.ID)-4:], 16, 32)
			return map[string]any{"passage_id": in.ID, "document_id": "doc_" + strings.Repeat("b", 64), "source_url": "https://example.com/fixture", "content_sha256": strings.Repeat("c", 64), "start": int(n) * 10, "end": int(n)*10 + 10, "total_chars": 1000, "untrusted_source_text": "0123456789"}, nil
		})
		if err != nil {
			t.Fatal(err)
		}
		model := &researchToolModel{}
		agent, err := llmagent.New(llmagent.Config{Name: "research-test", Model: model, Tools: []tool.Tool{read}, BeforeModelCallbacks: []llmagent.BeforeModelCallback{func(ctx adkagent.Context, req *adkmodel.LLMRequest) (*adkmodel.LLMResponse, error) {
			return researchBeforeModelInWorkspace(ctx, req, workspace)
		}}, AfterModelCallbacks: []llmagent.AfterModelCallback{researchAfterModel}, AfterToolCallbacks: []llmagent.AfterToolCallback{func(ctx adkagent.Context, called tool.Tool, args, result map[string]any, err error) (map[string]any, error) {
			return researchAfterToolInWorkspace(ctx, called, args, result, err, workspace)
		}}})
		if err != nil {
			t.Fatal(err)
		}
		cfg := runner.Config{AppName: "research-test", Agent: agent, SessionService: sessions, Compaction: &compaction.Config{TokenThreshold: 1500, EventRetentionSize: 2, Summarizer: researchFixedSummary{}}}
		r, err := runner.New(cfg)
		if err != nil {
			t.Fatal(err)
		}
		for _, err := range r.Run(ctx, "owner", created.Session.ID(), genai.NewContentFromText("Investigate the evidence", genai.RoleUser), adkagent.RunConfig{}) {
			if err != nil {
				t.Fatal(err)
			}
		}
		stored, err := sessions.Get(ctx, &session.GetRequest{AppName: "research-test", UserID: "owner", SessionID: created.Session.ID()})
		if err != nil {
			t.Fatal(err)
		}
		summaries := 0
		for event := range stored.Session.Events().All() {
			if event.Actions.Compaction != nil {
				summaries++
			}
		}
		if summaries < 2 {
			t.Fatalf("wanted multiple in-task compactions, got %d; prompt sizes=%v", summaries, model.sizes)
		}
		receipts := 0
		for key, value := range stored.Session.State().All() {
			if strings.HasPrefix(key, researchReceiptsKey+":") && value == true {
				receipts++
			}
		}
		if receipts != 48 {
			t.Fatalf("receipts lost across compaction: %d", receipts)
		}
		ledger := researchLedgerFromState(stored.Session.State())
		if ledger.PassageCount != 48 || len(ledger.Documents) != 1 || ledger.Documents[0].ReturnedChars != 480 {
			t.Fatalf("reading ledger lost across compaction: %+v", ledger)
		}

		// Creating a runner again proves the receipt authority is persisted session
		// state, rather than an in-process map on the prior agent instance.
		r2, err := runner.New(cfg)
		if err != nil {
			t.Fatal(err)
		}
		for _, err := range r2.Run(ctx, "owner", created.Session.ID(), genai.NewContentFromText("Continue", genai.RoleUser), adkagent.RunConfig{}) {
			if err != nil {
				t.Fatal(err)
			}
		}
		again, err := sessions.Get(ctx, &session.GetRequest{AppName: "research-test", UserID: "owner", SessionID: created.Session.ID()})
		if err != nil {
			t.Fatal(err)
		}
		retained := 0
		for key, value := range again.Session.State().All() {
			if strings.HasPrefix(key, researchReceiptsKey+":") && value == true {
				retained++
			}
		}
		if retained != receipts {
			t.Fatal("new runner lost evidence state")
		}
		if ledger := researchLedgerFromState(again.Session.State()); ledger.PassageCount != 48 || ledger.Documents[0].ReturnedChars != 480 {
			t.Fatal("new runner lost reading metadata")
		}

	})
}

type researchEvidenceInput struct {
	ID string `json:"id"`
}
type researchToolModel struct {
	calls int
	sizes []int
}

func (m *researchToolModel) Name() string { return "research-test" }
func (m *researchToolModel) GenerateContent(_ context.Context, req *adkmodel.LLMRequest, _ bool) iter.Seq2[*adkmodel.LLMResponse, error] {
	return func(yield func(*adkmodel.LLMResponse, error) bool) {
		m.calls++
		m.sizes = append(m.sizes, len(req.Contents))
		parts := []*genai.Part{{Text: "Finished fixture"}}
		if m.calls <= 12 {
			parts = nil
			for i := 0; i < 4; i++ {
				id := (m.calls-1)*4 + i + 1
				parts = append(parts, &genai.Part{FunctionCall: &genai.FunctionCall{ID: fmt.Sprint(id), Name: "read_document", Args: map[string]any{"id": fmt.Sprintf("pass_%064x", id)}}})
			}
		}
		yield(&adkmodel.LLMResponse{Content: &genai.Content{Role: "model", Parts: parts}, FinishReason: genai.FinishReasonStop, UsageMetadata: &genai.GenerateContentResponseUsageMetadata{PromptTokenCount: int32(len(req.Contents) * 200)}}, nil)
	}
}

type researchFixedSummary struct{}

func (researchFixedSummary) SummarizeEvents(_ context.Context, _ []*session.Event) (compaction.SummarizeResult, error) {
	return compaction.SummarizeResult{Content: genai.NewContentFromText("Continue investigation; exact evidence is retained in session state.", genai.RoleModel)}, nil
}
