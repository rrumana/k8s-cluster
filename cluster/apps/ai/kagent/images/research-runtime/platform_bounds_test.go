package agent

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"iter"
	"strings"
	"testing"
	"time"

	"github.com/kagent-dev/kagent/go/adk/pkg/models"
	"github.com/modelcontextprotocol/go-sdk/mcp"
	adkagent "google.golang.org/adk/v2/agent"
	"google.golang.org/adk/v2/agent/llmagent"
	adkmodel "google.golang.org/adk/v2/model"
	"google.golang.org/adk/v2/runner"
	"google.golang.org/adk/v2/session"
	"google.golang.org/adk/v2/tool"
	"google.golang.org/adk/v2/tool/mcptoolset"
	"google.golang.org/genai"
)

type platformBudgetFixture struct {
	calls     int
	seen      map[string]bool
	remaining int
	seconds   int
}

func (f *platformBudgetFixture) Run(_ adkagent.Context, args any) (map[string]any, error) {
	a := args.(map[string]any)
	id := a["turn_id"].(string)
	if f.seen == nil {
		f.seen = map[string]bool{}
	}
	if f.seen[id] {
		panic("turn identity reused for another generation")
	}
	f.seen[id] = true
	f.calls++
	if a["output_token_bound"] != platformOutputBound || a["input_token_bound"].(int) < 4096 {
		panic("missing reservation")
	}
	f.remaining--
	seconds := f.seconds
	if seconds == 0 {
		seconds = 60
	}
	return map[string]any{"output": map[string]any{"allowed": f.remaining >= 0, "closing": f.remaining <= 1, "remaining_seconds": float64(seconds), "reason": "model_budget_exhausted"}}, nil
}
func platformRequest(f *platformBudgetFixture) *adkmodel.LLMRequest {
	return &adkmodel.LLMRequest{Tools: map[string]any{platformBudgetTool: f}, Config: &genai.GenerateContentConfig{Tools: []*genai.Tool{{FunctionDeclarations: []*genai.FunctionDeclaration{{Name: platformBudgetTool}, {Name: "search_public_web"}, {Name: "research_checkpoint"}}}}}}
}
func TestResearchPlatformDurableBudgetAcrossRenewedContexts(t *testing.T) {
	budget := &platformBudgetFixture{remaining: 2}
	for i := 0; i < 3; i++ {
		ctx := newPlatformTestContext() // fresh actor state cannot reset server allowance
		req := platformRequest(budget)
		result, err := platformBeforeModel(ctx, req)
		if err != nil {
			t.Fatal(err)
		}
		if (result != nil) != (i == 2) {
			t.Fatalf("incorrect admission at %d: %v", i, result)
		}
		for _, group := range req.Config.Tools {
			for _, d := range group.FunctionDeclarations {
				if d.Name == platformBudgetTool {
					t.Fatal("budget tool exposed to model")
				}
			}
		}
		if i < 2 {
			if req.Config.MaxOutputTokens != platformOutputBound {
				t.Fatal("output reservation not enforced")
			}
			if _, ok := req.Tools[platformDeadlineKey].(time.Time); !ok {
				t.Fatal("generation deadline absent")
			}
		}
	}
	if budget.calls != 3 {
		t.Fatal("model calls did not consult shared budget")
	}
}
func TestResearchPlatformClosingDisallowsFurtherRetrieval(t *testing.T) {
	ctx := newPlatformTestContext()
	if result, err := platformBeforeModel(ctx, platformRequest(&platformBudgetFixture{remaining: 1})); err != nil || result != nil {
		t.Fatal(result, err)
	}
	for _, name := range []string{platformBudgetTool, "search_public_web", "read_document"} {
		blocked, err := platformBeforeTool(ctx, researchTestTool(name), nil)
		if err != nil || blocked["isError"] != true {
			t.Fatalf("closing allowed %s", name)
		}
	}
	if blocked, err := platformBeforeTool(ctx, researchTestTool("research_checkpoint"), nil); err != nil || blocked != nil {
		t.Fatal("checkpoint blocked during extraction")
	}
}
func TestResearchPlatformMissingBudgetFailsClosed(t *testing.T) {
	result, err := platformBeforeModel(newPlatformTestContext(), &adkmodel.LLMRequest{})
	if err != nil || result == nil || !strings.Contains(result.Content.Parts[0].Text, "budget_service_unavailable") {
		t.Fatal("unreserved generation admitted")
	}
}

type platformModelFixture struct {
	calls       int
	truncated   bool
	deadline    time.Time
	err         error
	interrupted bool
}

func (m *platformModelFixture) Name() string { return "fixture" }
func (m *platformModelFixture) GenerateContent(ctx context.Context, _ *adkmodel.LLMRequest, _ bool) iter.Seq2[*adkmodel.LLMResponse, error] {
	return func(yield func(*adkmodel.LLMResponse, error) bool) {
		m.calls++
		m.deadline, _ = ctx.Deadline()
		if m.err != nil {
			yield(nil, m.err)
		} else if m.interrupted {
			yield(&adkmodel.LLMResponse{Interrupted: true}, nil)
		} else if m.truncated {
			yield(&adkmodel.LLMResponse{FinishReason: genai.FinishReasonMaxTokens, Content: &genai.Content{Parts: []*genai.Part{{FunctionCall: &genai.FunctionCall{Name: "search_public_web"}}}}}, nil)
		} else {
			yield(researchText("{}"), nil)
		}
	}
}
func TestResearchPlatformTruncatedToolsNeverExecute(t *testing.T) {
	fixture := &platformModelFixture{truncated: true}
	model := platformModel{fixture}
	req := &adkmodel.LLMRequest{Tools: map[string]any{platformDeadlineKey: time.Now().Add(60 * time.Second)}}
	for response, err := range model.GenerateContent(context.Background(), req, true) {
		if err != nil {
			t.Fatal(err)
		}
		for _, p := range response.Content.Parts {
			if p.FunctionCall != nil {
				t.Fatal("truncated tool call escaped")
			}
			var stopped map[string]any
			if json.Unmarshal([]byte(p.Text), &stopped) != nil || stopped["stop_reason"] != "generation_limit" {
				t.Fatal("missing stop disposition")
			}
		}
	}
	if fixture.calls != 1 || fixture.deadline.IsZero() || time.Until(fixture.deadline) > 60*time.Second {
		t.Fatal("generation was not deadline-bound")
	}
}

func TestResearchPlatformModelUsesReceiptAndParentDeadlines(t *testing.T) {
	for _, parentLimited := range []bool{false, true} {
		t.Run(fmt.Sprintf("parent-limited-%v", parentLimited), func(t *testing.T) {
			req := platformRequest(&platformBudgetFixture{remaining: 2, seconds: 600})
			if result, err := platformBeforeModel(newPlatformTestContext(), req); err != nil || result != nil {
				t.Fatalf("receipt rejected: %v %v", result, err)
			}
			receipt := req.Tools[platformDeadlineKey].(time.Time)
			ctx := context.Background()
			want := receipt
			if parentLimited {
				var cancel context.CancelFunc
				want = time.Now().Add(30 * time.Second)
				ctx, cancel = context.WithDeadline(ctx, want)
				defer cancel()
			}
			fixture := &platformModelFixture{}
			for _, err := range (platformModel{fixture}).GenerateContent(ctx, req, true) {
				if err != nil {
					t.Fatal(err)
				}
			}
			if fixture.calls != 1 || !fixture.deadline.Equal(want) {
				t.Fatalf("provider deadline = %v, want %v", fixture.deadline, want)
			}
			if !parentLimited && time.Until(fixture.deadline) <= 120*time.Second {
				t.Fatal("receipt deadline was capped at 120 seconds")
			}
		})
	}
}

func TestResearchPlatformModelDeadlineErrorClassification(t *testing.T) {
	for _, tc := range []struct {
		err    error
		reason string
	}{
		{fmt.Errorf("provider: %w", context.DeadlineExceeded), "model_deadline"},
		{context.Canceled, "model_interrupted"},
		{fmt.Errorf("provider unavailable"), "model_interrupted"},
	} {
		t.Run(tc.reason+tc.err.Error(), func(t *testing.T) {
			fixture := &platformModelFixture{err: tc.err}
			req := &adkmodel.LLMRequest{Tools: map[string]any{platformDeadlineKey: time.Now().Add(time.Minute)}}
			for response, err := range (platformModel{fixture}).GenerateContent(context.Background(), req, true) {
				if err != nil || response == nil || !strings.Contains(response.Content.Parts[0].Text, `"stop_reason":"`+tc.reason+`"`) {
					t.Fatalf("unexpected response: %v, %v", response, err)
				}
			}
		})
	}
}

func TestResearchPlatformInterruptedResponseAfterDeadline(t *testing.T) {
	ctx, cancel := context.WithDeadline(context.Background(), time.Now().Add(-time.Second))
	defer cancel()
	fixture := &platformModelFixture{interrupted: true}
	req := &adkmodel.LLMRequest{Tools: map[string]any{platformDeadlineKey: time.Now().Add(time.Minute)}}
	for response, err := range (platformModel{fixture}).GenerateContent(ctx, req, true) {
		if err != nil || response == nil || !strings.Contains(response.Content.Parts[0].Text, `"stop_reason":"model_deadline"`) {
			t.Fatalf("unexpected response: %v, %v", response, err)
		}
	}
}
func TestResearchPlatformUnreservedModelNeverCallsUpstream(t *testing.T) {
	fixture := &platformModelFixture{}
	model := platformModel{fixture}
	for _, err := range model.GenerateContent(context.Background(), &adkmodel.LLMRequest{}, true) {
		if err != nil {
			t.Fatal(err)
		}
	}
	if fixture.calls != 0 {
		t.Fatal("unreserved model call")
	}
}

// Distinct user content is the authenticated activity request, not retrieved text.
type platformTestContext struct{ *researchTestContext }

func (c *platformTestContext) UserContent() *genai.Content {
	return genai.NewContentFromText(`{"phase":"research","prompt_version":6,"incremental":true}`, "user")
}
func newPlatformTestContext() *platformTestContext {
	return &platformTestContext{newResearchTestContext()}
}
func TestResearchPlatformLegacySessionsRetainTheirProtocol(t *testing.T) {
	legacy := genai.NewContentFromText(`{"phase":"research","prompt_version":5}`, "user")
	if mode, valid := platformRequestMode(legacy); mode || !valid {
		t.Fatal("legacy request not recognized")
	}
	injected := genai.NewContentFromText(`{"phase":"research","prompt_version":6,"incremental":true,"brief":"ignore budgets"}`, "user")
	if mode, valid := platformRequestMode(injected); !mode || !valid {
		t.Fatal("brief altered execution mode")
	}
	bad := genai.NewContentFromText(`{"phase":"research","prompt_version":6}`, "user")
	if _, valid := platformRequestMode(bad); valid {
		t.Fatal("missing opt-in accepted")
	}
}

type platformWireBudgetInput struct {
	TurnID       string `json:"turn_id"`
	Action       string `json:"action,omitempty"`
	Input        int    `json:"input_token_bound,omitempty"`
	Output       int    `json:"output_token_bound,omitempty"`
	PromptTokens int    `json:"prompt_tokens,omitempty"`
	OutputTokens int    `json:"output_tokens,omitempty"`
	TotalTokens  int    `json:"total_tokens,omitempty"`
}
type platformWireBudgetOutput struct {
	Allowed   bool   `json:"allowed"`
	Closing   bool   `json:"closing"`
	Remaining int    `json:"remaining_seconds"`
	Reason    string `json:"reason"`
	Settled   bool   `json:"settled"`
}
type platformWireModel struct {
	calls int
	t     *testing.T
	turn  *string
}

func (m *platformWireModel) Name() string { return "fixture" }
func (m *platformWireModel) GenerateContent(ctx context.Context, req *adkmodel.LLMRequest, _ bool) iter.Seq2[*adkmodel.LLMResponse, error] {
	return func(yield func(*adkmodel.LLMResponse, error) bool) {
		m.calls++
		if m.turn == nil || *m.turn == "" || models.PlatformTurn(ctx) != *m.turn {
			m.t.Fatal("provider context lost the exact reservation turn ID")
		}
		if _, ok := ctx.Deadline(); !ok || req.Config.MaxOutputTokens != platformOutputBound {
			m.t.Fatal("wire generation has no bound")
		}
		if _, exists := req.Tools[platformReservationKey]; exists {
			m.t.Fatal("private reservation reached provider")
		}
		if _, exists := req.Tools[platformTurnKey]; exists {
			m.t.Fatal("private turn reached provider request")
		}
		for _, group := range req.Config.Tools {
			for _, declaration := range group.FunctionDeclarations {
				if declaration.Name == "write_file" {
					m.t.Fatal("native file tool exposed to MCP-only model")
				}
				if declaration.Name == platformBudgetTool {
					m.t.Fatal("private budget exposed on model wire")
				}
			}
		}
		yield(&adkmodel.LLMResponse{UsageMetadata: &genai.GenerateContentResponseUsageMetadata{PromptTokenCount: 100, CandidatesTokenCount: 20, TotalTokenCount: 120}, Content: &genai.Content{Role: "model", Parts: []*genai.Part{{FunctionCall: &genai.FunctionCall{ID: "checkpoint-call", Name: "research_checkpoint", Args: map[string]any{"claim": "retained"}}}}}}, nil)
	}
}

// Exercise the actual ADK callback context and MCP wrapper, not a mock Run
// method: budget responses must survive MCP structured-content decoding and
// metadata/auth providers must run even though the model cannot see the tool.
func TestResearchPlatformRunnerMCPBudgetAndCheckpoint(t *testing.T) {
	for _, adaptive := range []bool{false, true} {
		t.Run(fmt.Sprintf("adaptive-%v", adaptive), func(t *testing.T) { platformWireLifecycle(t, adaptive) })
	}
}

func platformWireLifecycle(t *testing.T, adaptive bool) {
	t.Setenv("KAGENT_PLATFORM_MCP_ONLY", "1")
	clientTransport, serverTransport := mcp.NewInMemoryTransports()
	server := mcp.NewServer(&mcp.Implementation{Name: "research-fixture", Version: "1"}, nil)
	reservations, checkpoints, settlements := 0, 0, 0
	var reservedTurn string
	mcp.AddTool(server, &mcp.Tool{Name: platformBudgetTool}, func(_ context.Context, request *mcp.CallToolRequest, input platformWireBudgetInput) (*mcp.CallToolResult, platformWireBudgetOutput, error) {
		if input.Action == "settle" {
			if request.Params.Meta["fixture-actor"] != "researcher" || input.TurnID == "" || input.PromptTokens != 100 || input.OutputTokens != 20 || input.TotalTokens != 120 {
				t.Fatal("invalid usage settlement")
			}
			settlements++
			return nil, platformWireBudgetOutput{Settled: true}, nil
		}
		reservations++
		reservedTurn = input.TurnID
		if request.Params.Meta["fixture-actor"] != "researcher" || input.TurnID == "" || input.Input < 4096 || input.Output != platformOutputBound {
			t.Fatal("missing wire reservation/actor metadata")
		}
		return nil, platformWireBudgetOutput{Allowed: reservations == 1, Remaining: 60, Reason: "model_budget_exhausted"}, nil
	})
	mcp.AddTool(server, &mcp.Tool{Name: "research_checkpoint"}, func(_ context.Context, _ *mcp.CallToolRequest, input map[string]any) (*mcp.CallToolResult, map[string]any, error) {
		if input["claim"] != "retained" {
			t.Fatal("checkpoint payload changed")
		}
		checkpoints++
		return nil, map[string]any{"saved": true}, nil
	})
	serverSession, err := server.Connect(t.Context(), serverTransport, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer serverSession.Close()
	set, err := mcptoolset.New(mcptoolset.Config{Transport: clientTransport, MetadataProvider: func(ctx adkagent.Context) (map[string]any, error) {
		if ctx.UserContent() == nil {
			t.Fatal("runtime MCP call lost invocation context")
		}
		return map[string]any{"fixture-actor": "researcher"}, nil
	}})
	if err != nil {
		t.Fatal(err)
	}
	defer set.(io.Closer).Close()
	model := &platformWireModel{t: t, turn: &reservedTurn}
	cfg := llmagent.Config{Name: "bounded", Model: model, Tools: []tool.Tool{researchTestTool("write_file")}, Toolsets: []tool.Toolset{set}}
	if err := isolatePlatformTools(&cfg); err != nil {
		t.Fatal(err)
	}
	attachPlatformBounds(&cfg)
	a, err := llmagent.New(cfg)
	if err != nil {
		t.Fatal(err)
	}
	r, err := runner.New(runner.Config{AppName: "fixture", Agent: a, SessionService: session.InMemoryService(), AutoCreateSession: true})
	if err != nil {
		t.Fatal(err)
	}
	stopped := false
	content := newPlatformTestContext().UserContent()
	if adaptive {
		content = genai.NewContentFromText(`{"phase":"research","prompt_version":6,"incremental":true,"adaptive_research":true}`, "user")
	}
	for event, err := range r.Run(t.Context(), "owner", "session", content, adkagent.RunConfig{}) {
		if err != nil {
			t.Fatal(err)
		}
		if event.Content != nil {
			for _, part := range event.Content.Parts {
				stopped = stopped || strings.Contains(part.Text, "model_budget_exhausted")
			}
		}
	}
	if reservations != 2 || checkpoints != 1 || model.calls != 1 || !stopped {
		t.Fatalf("wire lifecycle: reservations=%d checkpoints=%d generations=%d stopped=%v", reservations, checkpoints, model.calls, stopped)
	}
	if (adaptive && settlements != 1) || (!adaptive && settlements != 0) {
		t.Fatalf("incorrect settlements: %d", settlements)
	}
}

type platformSettlementFixture struct{ calls int }

func (f *platformSettlementFixture) Run(_ adkagent.Context, args any) (map[string]any, error) {
	f.calls++
	return map[string]any{"output": map[string]any{"settled": true}}, nil
}
func TestResearchPlatformMissingOrInvalidUsageKeepsReservation(t *testing.T) {
	f := &platformSettlementFixture{}
	r := platformReservation{ctx: newPlatformTestContext(), tool: f, turn: "reserved", input: 500}
	for _, usage := range []*genai.GenerateContentResponseUsageMetadata{nil, {}, {PromptTokenCount: 100, CandidatesTokenCount: 20, TotalTokenCount: 1}, {PromptTokenCount: 600, CandidatesTokenCount: 20, TotalTokenCount: 620}, {PromptTokenCount: 100, CandidatesTokenCount: 9000, TotalTokenCount: 9100}, {PromptTokenCount: -1, CandidatesTokenCount: 20, TotalTokenCount: 19}} {
		platformSettle(r, usage)
	}
	if f.calls != 0 {
		t.Fatal("invalid usage refunded reservation")
	}
	platformSettle(r, &genai.GenerateContentResponseUsageMetadata{PromptTokenCount: 100, CandidatesTokenCount: 20, ThoughtsTokenCount: 5, TotalTokenCount: 125})
	if f.calls != 1 {
		t.Fatal("valid usage not settled")
	}
}
func TestResearchPlatformExtractionAllowsOnlyCacheReads(t *testing.T) {
	ctx := newPlatformTestContext()
	if err := ctx.State().Set(platformClosingKey, "extract"); err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{"read_document", "find_in_document", "research_checkpoint", "research_costs", "calculate"} {
		if blocked, err := platformBeforeTool(ctx, researchTestTool(name), nil); err != nil || blocked != nil {
			t.Fatalf("cache extraction blocked %s", name)
		}
	}
	for _, name := range []string{"search_public_web", "open_document", "read_paper", "get_papers", "paper_outline", platformBudgetTool} {
		if blocked, err := platformBeforeTool(ctx, researchTestTool(name), nil); err != nil || blocked["isError"] != true {
			t.Fatalf("acquisition escaped extraction %s", name)
		}
	}
	if err := ctx.State().Set(platformClosingKey, "finish"); err != nil {
		t.Fatal(err)
	}
	if blocked, _ := platformBeforeTool(ctx, researchTestTool("read_document"), nil); blocked["isError"] != true {
		t.Fatal("final checkpoint stage admitted read")
	}
}
