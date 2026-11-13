package agent

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"

	adkagent "google.golang.org/adk/v2/agent"
	"google.golang.org/adk/v2/plugin"
	"google.golang.org/adk/v2/session"
	"google.golang.org/genai"
)

const researchBriefMessagesKey = "research:user_messages"

type researchBriefMessage struct {
	InvocationID string `json:"invocation_id"`
	Text         string `json:"text"`
}

func researchDecodeBrief(raw string) ([]researchBriefMessage, error) {
	var messages []researchBriefMessage
	if raw == "" {
		return nil, nil
	}
	if err := json.Unmarshal([]byte(raw), &messages); err != nil {
		return nil, fmt.Errorf("decode authoritative research instructions: %w", err)
	}
	return messages, nil
}
func researchBriefMessages(ctx adkagent.Context) ([]researchBriefMessage, error) {
	return researchDecodeBrief(researchState(ctx, researchBriefMessagesKey))
}

// ResearchBriefPlugin persists owner instructions before model execution.
// Model callback contexts deliberately do not expose the native session, and
// their state deltas may be lost when a generation is canceled before responding.
func ResearchBriefPlugin(store session.Service) (*plugin.Plugin, error) {
	if !researchReportGate.Get() {
		return nil, nil
	}
	return researchBriefPlugin(store)
}
func researchBriefPlugin(store session.Service) (*plugin.Plugin, error) {
	return plugin.New(plugin.Config{Name: "research_owner_instructions", BeforeRunCallback: func(ctx adkagent.InvocationContext) (*genai.Content, error) {
		sess := ctx.Session()
		raw, _ := sess.State().Get(researchBriefMessagesKey)
		stored, ok := raw.(string)
		if raw != nil && !ok {
			return nil, fmt.Errorf("invalid stored research instructions")
		}
		previous, err := researchDecodeBrief(stored)
		if err != nil {
			return nil, err
		}
		var messages []researchBriefMessage
		appendMessage := func(id, text string) {
			if strings.TrimSpace(text) == "" {
				return
			}
			for _, m := range messages {
				if m.InvocationID == id && m.Text == text {
					return
				}
			}
			messages = append(messages, researchBriefMessage{InvocationID: id, Text: text})
		}
		// User events are durable even if their canceled model invocation never
		// committed callback state. Compaction records also say Author=user, so
		// exclude them explicitly rather than accepting role labels as authority.
		for event := range sess.Events().All() {
			if event.Author != "user" || event.Actions.Compaction != nil || event.Content == nil || event.Content.Role != "user" {
				continue
			}
			var text strings.Builder
			for _, p := range event.Content.Parts {
				if !p.Thought {
					text.WriteString(p.Text)
				}
			}
			appendMessage(event.InvocationID, text.String())
		}
		var prefix []researchBriefMessage
		for _, old := range previous {
			found := false
			for _, current := range messages {
				if old.InvocationID == current.InvocationID && old.Text == current.Text {
					found = true
					break
				}
			}
			if old.InvocationID == "original" && len(messages) > 0 && strings.HasPrefix(messages[0].Text, old.Text) {
				found = true
			}
			if !found {
				prefix = append(prefix, old)
			}
		}
		messages = append(prefix, messages...)
		if len(messages) == 0 {
			legacy, _ := sess.State().Get("research:brief")
			if text, ok := legacy.(string); ok {
				appendMessage("original", text)
			}
		}
		if content := ctx.UserContent(); content != nil {
			var text strings.Builder
			for _, p := range content.Parts {
				if !p.Thought {
					text.WriteString(p.Text)
				}
			}
			appendMessage(ctx.InvocationID(), text.String())
		}
		if len(messages) == 0 {
			return nil, nil
		}
		encoded, err := json.Marshal(messages)
		if err != nil {
			return nil, fmt.Errorf("encode research user instructions: %w", err)
		}
		event := session.NewEvent(ctx, ctx.InvocationID())
		event.Author = ctx.Agent().Name()
		event.Actions.StateDelta = map[string]any{researchBriefMessagesKey: string(encoded), "research:brief": messages[0].Text}
		if err := store.AppendEvent(ctx, sess, event); err != nil {
			return nil, fmt.Errorf("persist research user instructions: %w", err)
		}
		return nil, nil
	}})
}

// This projection runs in model callbacks, after the runner has committed the
// authoritative instructions. The workspace is a protected recovery aid.
func researchProjectBrief(ctx adkagent.Context, workspace string) error {
	raw := researchState(ctx, researchBriefMessagesKey)
	if raw == "" {
		return nil
	}
	if _, err := researchDecodeBrief(raw); err != nil {
		return err
	}
	target := filepath.Join(workspace, "research", "brief.json")
	if existing, err := os.ReadFile(target); err == nil && string(existing) == raw {
		return nil
	}
	if err := os.MkdirAll(filepath.Dir(target), 0700); err != nil {
		return err
	}
	return writeResearchArtifact(target, []byte(raw))
}
func researchCriticCacheKey(ctx adkagent.Context, packet string) string {
	brief := researchState(ctx, researchBriefMessagesKey)
	if brief == "" {
		brief = researchState(ctx, "research:brief")
	}
	if brief == "" {
		return researchCriticKey + packet
	}
	sum := sha256.Sum256([]byte(packet + "\x00" + brief))
	return researchCriticKey + hex.EncodeToString(sum[:])
}
