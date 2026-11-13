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
)

const researchBriefMessagesKey = "research:user_messages"

type researchBriefMessage struct {
	InvocationID string `json:"invocation_id"`
	Text         string `json:"text"`
}

func researchBriefMessages(ctx adkagent.Context) ([]researchBriefMessage, error) {
	var messages []researchBriefMessage
	raw := researchState(ctx, researchBriefMessagesKey)
	if raw == "" {
		return nil, nil
	}
	if err := json.Unmarshal([]byte(raw), &messages); err != nil {
		return nil, fmt.Errorf("decode authoritative research instructions: %w", err)
	}
	return messages, nil
}

// Capture the incoming user content, rather than a model-written summary or a
// tool response that happens to use the user role. The native state survives
// compaction and checkpoints; subsequent instructions remain authoritative.
func researchRecordBrief(ctx adkagent.Context, workspace string) error {
	messages, err := researchBriefMessages(ctx)
	if err != nil {
		return err
	}
	appendMessage := func(id, text string) {
		if strings.TrimSpace(text) == "" {
			return
		}
		for _, message := range messages {
			if message.InvocationID == id {
				return
			}
		}
		messages = append(messages, researchBriefMessage{InvocationID: id, Text: text})
	}
	if len(messages) == 0 {
		if sess := ctx.Session(); sess != nil {
			for event := range sess.Events().All() {
				if event.Author == "user" && event.Actions.Compaction == nil && event.Content != nil && event.Content.Role == "user" {
					var text strings.Builder
					for _, part := range event.Content.Parts {
						if !part.Thought {
							text.WriteString(part.Text)
						}
					}
					appendMessage(event.InvocationID, text.String())
				}
			}
		}
		if len(messages) == 0 {
			appendMessage("original", researchState(ctx, "research:brief"))
		}
	}
	if content := ctx.UserContent(); content != nil {
		var text strings.Builder
		for _, part := range content.Parts {
			if !part.Thought {
				text.WriteString(part.Text)
			}
		}
		appendMessage(ctx.InvocationID(), text.String())
	}
	if len(messages) == 0 {
		return nil
	}
	encoded, err := json.Marshal(messages)
	if err != nil {
		return fmt.Errorf("encode research user messages: %w", err)
	}
	if string(encoded) == researchState(ctx, researchBriefMessagesKey) {
		if _, err := os.Stat(filepath.Join(workspace, "research", "brief.json")); err == nil {
			return nil
		}
	}
	if err := ctx.State().Set(researchBriefMessagesKey, string(encoded)); err != nil {
		return err
	}
	if err := ctx.State().Set("research:brief", messages[0].Text); err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Join(workspace, "research"), 0700); err != nil {
		return err
	}
	return writeResearchArtifact(filepath.Join(workspace, "research", "brief.json"), encoded)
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
