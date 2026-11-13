package agent

import (
	"context"
	"errors"
	"iter"
	"path/filepath"
	"testing"

	adkagent "google.golang.org/adk/v2/agent"
	"google.golang.org/adk/v2/agent/llmagent"
	adkmodel "google.golang.org/adk/v2/model"
	"google.golang.org/adk/v2/plugin"
	"google.golang.org/adk/v2/runner"
	"google.golang.org/adk/v2/session"
	"google.golang.org/genai"

	localsession "github.com/kagent-dev/kagent/go/adk/pkg/session"
)

func TestResearchBriefRetainsCanceledTurnInput(t *testing.T) {
	t.Run("Given a saved native conversation, when a generation is canceled before responding and the owner corrects it, assert that all instructions survive reopening SQLite", func(t *testing.T) {
		path := "sqlite:///" + filepath.Join(t.TempDir(), "session.db")
		store, err := localsession.NewLocalSessionService(path)
		if err != nil {
			t.Fatal(err)
		}
		created, err := store.Create(t.Context(), &session.CreateRequest{AppName: "brief-cancel", UserID: "owner"})
		if err != nil {
			t.Fatal(err)
		}
		workspace := t.TempDir()
		inputs := []string{"Research public construction products", "Prefer custom batteries", "Correct the typical rack power to 500 W"}
		for i, text := range inputs {
			store, err = localsession.NewLocalSessionService(path)
			if err != nil {
				t.Fatal(err)
			}
			var model adkmodel.LLM = briefReplyModel{}
			runCtx, cancel := context.WithCancel(t.Context())
			if i == 1 {
				block := &briefCancelModel{entered: make(chan struct{})}
				model = block
				go func() {
					select {
					case <-block.entered:
						cancel()
					case <-runCtx.Done():
					}
				}()
			}
			agent, err := llmagent.New(llmagent.Config{Name: "writer", Model: model, BeforeModelCallbacks: []llmagent.BeforeModelCallback{func(ctx adkagent.Context, _ *adkmodel.LLMRequest) (*adkmodel.LLMResponse, error) {
				return nil, researchProjectBrief(ctx, workspace)
			}}})
			if err != nil {
				t.Fatal(err)
			}
			briefPlugin, err := researchBriefPlugin(store)
			if err != nil {
				t.Fatal(err)
			}
			r, err := runner.New(runner.Config{AppName: "brief-cancel", Agent: agent, SessionService: store, PluginConfig: runner.PluginConfig{Plugins: []*plugin.Plugin{briefPlugin}}})
			if err != nil {
				t.Fatal(err)
			}
			for _, err := range r.Run(runCtx, "owner", created.Session.ID(), genai.NewContentFromText(text, genai.RoleUser), adkagent.RunConfig{}) {
				if err != nil && !errors.Is(err, context.Canceled) {
					t.Fatal(err)
				}
			}
			cancel()
		}
		store, err = localsession.NewLocalSessionService(path)
		if err != nil {
			t.Fatal(err)
		}
		loaded, err := store.Get(t.Context(), &session.GetRequest{AppName: "brief-cancel", UserID: "owner", SessionID: created.Session.ID()})
		if err != nil {
			t.Fatal(err)
		}
		raw, err := loaded.Session.State().Get(researchBriefMessagesKey)
		if err != nil {
			t.Fatal(err)
		}
		ctx := newResearchTestContext()
		ctx.state[researchBriefMessagesKey] = raw
		messages, err := researchBriefMessages(ctx)
		if err != nil || len(messages) != len(inputs) {
			t.Fatalf("canceled owner instruction was lost: %+v %v", messages, err)
		}
		for i, m := range messages {
			if m.Text != inputs[i] {
				t.Fatalf("owner instruction order changed: %+v", messages)
			}
		}
	})
}

type briefCancelModel struct{ entered chan struct{} }

func (*briefCancelModel) Name() string { return "canceled-brief-fixture" }
func (m *briefCancelModel) GenerateContent(ctx context.Context, _ *adkmodel.LLMRequest, _ bool) iter.Seq2[*adkmodel.LLMResponse, error] {
	return func(yield func(*adkmodel.LLMResponse, error) bool) {
		close(m.entered)
		<-ctx.Done()
		yield(nil, ctx.Err())
	}
}
