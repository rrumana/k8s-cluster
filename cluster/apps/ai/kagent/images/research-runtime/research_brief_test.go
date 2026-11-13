package agent

import (
	"context"
	"encoding/json"
	"iter"
	"maps"
	"os"
	"path/filepath"
	"strings"
	"testing"

	adkagent "google.golang.org/adk/v2/agent"
	"google.golang.org/adk/v2/agent/llmagent"
	adkmodel "google.golang.org/adk/v2/model"
	"google.golang.org/adk/v2/plugin"
	"google.golang.org/adk/v2/runner"
	"google.golang.org/adk/v2/session"
	"google.golang.org/genai"
)

func TestResearchBriefRetainsClarifications(t *testing.T) {
	t.Run("Given a resumed conversation, when the owner revises the brief, assert that the critic sees ordered instructions and old approvals cannot be reused", func(t *testing.T) {
		sessions := session.InMemoryService()
		created, err := sessions.Create(t.Context(), &session.CreateRequest{AppName: "brief-test", UserID: "owner"})
		if err != nil {
			t.Fatal(err)
		}
		// ADK summaries also use Author=user. They are model-generated state,
		// not a new owner instruction.
		summary := session.NewEvent(t.Context(), "summary")
		summary.Author = "user"
		summary.Content = genai.NewContentFromText("MODEL_SUMMARY_IS_NOT_AN_OWNER_CORRECTION", genai.RoleUser)
		summary.Actions.Compaction = &session.EventCompaction{StartTimestamp: summary.Timestamp, EndTimestamp: summary.Timestamp, CompactedContent: summary.Content}
		if err := sessions.AppendEvent(t.Context(), created.Session, summary); err != nil {
			t.Fatal(err)
		}
		workspace := t.TempDir()
		briefPlugin, err := researchBriefPlugin(sessions)
		if err != nil {
			t.Fatal(err)
		}
		original := []string{"Compare public storage products", "Prefer a custom solution", "Correct the typical load to 500 W; 1200 W is peak"}
		var previousKey string
		for _, message := range original {
			agent, err := llmagent.New(llmagent.Config{Name: "writer", Model: briefReplyModel{}, BeforeModelCallbacks: []llmagent.BeforeModelCallback{func(ctx adkagent.Context, req *adkmodel.LLMRequest) (*adkmodel.LLMResponse, error) {
				return nil, researchProjectBrief(ctx, workspace)
			}}})
			if err != nil {
				t.Fatal(err)
			}
			// Rebuilding the runner models resumption from the durable session store.
			r, err := runner.New(runner.Config{AppName: "brief-test", Agent: agent, SessionService: sessions, PluginConfig: runner.PluginConfig{Plugins: []*plugin.Plugin{briefPlugin}}})
			if err != nil {
				t.Fatal(err)
			}
			for _, err := range r.Run(t.Context(), "owner", created.Session.ID(), genai.NewContentFromText(message, genai.RoleUser), adkagent.RunConfig{}) {
				if err != nil {
					t.Fatal(err)
				}
			}
			loaded, err := sessions.Get(t.Context(), &session.GetRequest{AppName: "brief-test", UserID: "owner", SessionID: created.Session.ID()})
			if err != nil {
				t.Fatal(err)
			}
			state := newResearchTestContext()
			maps.Insert(state.state, loaded.Session.State().All())
			packet, err := researchCriticPacket(state, map[string]any{"rendered_report": "Unchanged draft"})
			if err != nil {
				t.Fatal(err)
			}
			encoded, _ := json.Marshal(packet)
			if !strings.Contains(string(encoded), message) {
				t.Fatalf("critic lost current owner input: %s", encoded)
			}
			key := researchCriticCacheKey(state, strings.Repeat("a", 64))
			if key == previousKey {
				t.Fatal("changed user instructions reused approval identity")
			}
			previousKey = key
		}
		encoded, err := os.ReadFile(filepath.Join(workspace, "research/brief.json"))
		if err != nil {
			t.Fatal(err)
		}
		var saved []researchBriefMessage
		if err := json.Unmarshal(encoded, &saved); err != nil {
			t.Fatal(err)
		}
		if len(saved) != len(original) {
			t.Fatalf("user turns duplicated or missing: %s", encoded)
		}
		for i, m := range saved {
			if m.Text != original[i] {
				t.Fatalf("owner instruction order changed: %s", encoded)
			}
		}
		if !researchProtectedWrite(workspace, "research/brief.json") {
			t.Fatal("writer can alter authoritative instructions")
		}
	})
}

type briefReplyModel struct{}

func (briefReplyModel) Name() string { return "brief-fixture" }
func (briefReplyModel) GenerateContent(_ context.Context, _ *adkmodel.LLMRequest, _ bool) iter.Seq2[*adkmodel.LLMResponse, error] {
	return func(yield func(*adkmodel.LLMResponse, error) bool) { yield(researchText("Acknowledged"), nil) }
}
