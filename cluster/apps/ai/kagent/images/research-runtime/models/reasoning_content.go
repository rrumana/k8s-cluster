package models

import (
	"encoding/json"
	"strings"

	"github.com/openai/openai-go/v3"
	"github.com/openai/openai-go/v3/packages/param"
	"github.com/openai/openai-go/v3/packages/respjson"
	"github.com/openai/openai-go/v3/shared/constant"
)

// Compatible thinking APIs carry continuation state separately from the answer.
// Preserve it as ADK thought parts, then replay it in its original wire field.
func openAIReasoningContent(fields map[string]respjson.Field) (string, bool) {
	field, exists := fields["reasoning_content"]
	if !exists {
		return "", false
	}
	var text string
	if err := json.Unmarshal([]byte(field.Raw()), &text); err != nil {
		return "", false
	}
	return text, true
}

func openAIAssistantMessage(text, reasoning []string, hasReasoning bool) openai.ChatCompletionAssistantMessageParam {
	message := openai.ChatCompletionAssistantMessageParam{Role: constant.Assistant("assistant")}
	if len(text) > 0 || hasReasoning {
		message.Content.OfString = param.NewOpt(strings.Join(text, "\n"))
	}
	if hasReasoning {
		message.SetExtraFields(map[string]any{"reasoning_content": strings.Join(reasoning, "")})
	}
	return message
}
