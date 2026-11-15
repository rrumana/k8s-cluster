package agent

import (
	"context"
	"encoding/json"
	"fmt"
	"iter"
	"time"

	"github.com/google/uuid"
	"github.com/kagent-dev/kagent/go/pkg/logging"
	adkagent "google.golang.org/adk/v2/agent"
	"google.golang.org/adk/v2/agent/llmagent"
	adkmodel "google.golang.org/adk/v2/model"
	"google.golang.org/adk/v2/tool"
	"google.golang.org/genai"
)

const platformBudgetTool = "research_budget"
const platformDeadlineKey = "platform:request_deadline"
const platformLegacyKey = "platform:legacy_request"
const platformClosingKey = "platform:closing"
const platformOutputBound = 8192

type platformRunnable interface {
	Run(adkagent.Context, any) (map[string]any, error)
}

// The callback owns reservation arguments and hides its tool from the model.
// Reservations are conservative upper bounds, never fabricated usage figures.
func platformBeforeModel(ctx adkagent.Context, req *adkmodel.LLMRequest) (*adkmodel.LLMResponse, error) {
	mode, valid := platformRequestMode(ctx.UserContent())
	if !valid {
		return platformStopped("invalid_platform_request"), nil
	}
	if !mode {
		if req.Tools == nil {
			req.Tools = make(map[string]any)
		}
		req.Tools[platformLegacyKey] = true
		platformFilterTools(req, false)
		return nil, nil
	}
	reserve, ok := req.Tools[platformBudgetTool].(platformRunnable)
	if !ok {
		return platformStopped("budget_service_unavailable"), nil
	}
	if req.Config == nil {
		req.Config = &genai.GenerateContentConfig{}
	}
	req.Config.MaxOutputTokens = platformOutputBound
	platformFilterTools(req, false)
	encoded, err := json.Marshal(req)
	if err != nil || len(encoded) > 512*1024 {
		return platformStopped("context_budget_exhausted"), nil
	}
	// UTF-8 bytes plus a generous framing allowance bound text tokenization.
	// The private runtime has no image/audio tools. Do not estimate actual usage
	// by dividing bytes; the durable ledger deliberately charges the full bound.
	inputBound := len(encoded) + 4096 + 64*len(req.Contents)
	result, err := reserve.Run(ctx, map[string]any{
		"turn_id": uuid.NewString(), "input_token_bound": inputBound,
		"output_token_bound": platformOutputBound,
	})
	if err != nil {
		return platformStopped("budget_service_unavailable"), nil
	}
	payload := platformPayload(result)
	allowed, _ := payload["allowed"].(bool)
	if !allowed {
		reason, _ := payload["reason"].(string)
		if reason == "" {
			reason = "model_budget_exhausted"
		}
		return platformStopped(reason), nil
	}
	remaining := platformNumber(payload["remaining_seconds"])
	if remaining <= 0 || remaining > 600 {
		return platformStopped("invalid_budget_receipt"), nil
	}
	deadline := time.Now().Add(time.Duration(remaining) * time.Second)
	if req.Tools == nil {
		req.Tools = make(map[string]any)
	}
	req.Tools[platformDeadlineKey] = deadline
	closing, _ := payload["closing"].(bool)
	if err := ctx.State().Set(platformClosingKey, closing); err != nil {
		return nil, err
	}
	if closing {
		platformFilterTools(req, true)
		closingText := "Execution budget is closing. Do not search or read more documents. Call research_checkpoint with the useful claims and exact passages already read, qualifications and remaining gaps, then return the final slice JSON. Do not invent evidence to fill gaps."
		if req.Config.SystemInstruction == nil {
			req.Config.SystemInstruction = &genai.Content{Role: "system"}
		}
		req.Config.SystemInstruction.Parts = append(req.Config.SystemInstruction.Parts, &genai.Part{Text: closingText})
	}
	return nil, nil
}

func platformRequestMode(content *genai.Content) (bool, bool) {
	if content == nil {
		return false, false
	}
	var raw string
	for _, part := range content.Parts {
		if part != nil {
			raw += part.Text
		}
	}
	var request struct {
		Phase       string `json:"phase"`
		Version     int    `json:"prompt_version"`
		Incremental bool   `json:"incremental"`
	}
	if json.Unmarshal([]byte(raw), &request) != nil || request.Phase != "research" {
		return false, false
	}
	if request.Version == 6 && request.Incremental {
		return true, true
	}
	return false, !request.Incremental && (request.Version == 4 || request.Version == 5)
}

func platformNumber(v any) int64 {
	switch n := v.(type) {
	case float64:
		return int64(n)
	case int:
		return int64(n)
	case int64:
		return n
	case json.Number:
		value, _ := n.Int64()
		return value
	default:
		return 0
	}
}

func platformPayload(result map[string]any) map[string]any {
	if nested, ok := result["output"].(map[string]any); ok {
		return nested
	}
	if raw, ok := result["output"].(string); ok {
		var parsed map[string]any
		if json.Unmarshal([]byte(raw), &parsed) == nil {
			return parsed
		}
	}
	return result
}

func platformFilterTools(req *adkmodel.LLMRequest, closing bool) {
	if req.Config == nil {
		return
	}
	var groups []*genai.Tool
	for _, group := range req.Config.Tools {
		if group == nil {
			continue
		}
		copy := *group
		copy.FunctionDeclarations = nil
		for _, declaration := range group.FunctionDeclarations {
			if declaration == nil || declaration.Name == platformBudgetTool {
				continue
			}
			if closing && declaration.Name != "research_checkpoint" && declaration.Name != "research_progress" {
				continue
			}
			copy.FunctionDeclarations = append(copy.FunctionDeclarations, declaration)
		}
		if len(copy.FunctionDeclarations) > 0 {
			groups = append(groups, &copy)
		}
	}
	req.Config.Tools = groups
}

func platformBeforeTool(ctx adkagent.Context, t tool.Tool, _ map[string]any) (map[string]any, error) {
	if t.Name() == platformBudgetTool {
		return map[string]any{"isError": true, "error": "Runtime-only budget reservation; finish with existing evidence."}, nil
	}
	closing, _ := ctx.State().Get(platformClosingKey)
	if closing == true && t.Name() != "research_checkpoint" && t.Name() != "research_progress" {
		return map[string]any{"isError": true, "error": "Slice is closing; checkpoint existing evidence and finish."}, nil
	}
	return nil, nil
}

func platformStopped(reason string) *adkmodel.LLMResponse {
	// The service harvests acknowledged checkpoints even if this terminal artifact
	// contains no finding. It never interprets a runtime stop as completed research.
	data, _ := json.Marshal(map[string]any{"slice_state": "blocked", "stop_reason": reason,
		"finding": "", "sources": []any{}, "limitations": []string{"Research slice stopped: " + reason}})
	return researchText(string(data))
}

type platformModel struct{ adkmodel.LLM }

func (m platformModel) GenerateContent(ctx context.Context, req *adkmodel.LLMRequest, stream bool) iter.Seq2[*adkmodel.LLMResponse, error] {
	return func(yield func(*adkmodel.LLMResponse, error) bool) {
		legacy := req.Tools[platformLegacyKey] == true
		deadline, ok := req.Tools[platformDeadlineKey].(time.Time)
		// Callback-to-wrapper metadata is consumed before the request reaches
		// the provider or ADK postprocessing, where every entry must be a tool.
		delete(req.Tools, platformLegacyKey)
		delete(req.Tools, platformDeadlineKey)
		if legacy {
			for response, err := range m.LLM.GenerateContent(ctx, req, stream) {
				if !yield(response, err) {
					return
				}
			}
			return
		}
		if !ok {
			yield(platformStopped("missing_budget_receipt"), nil)
			return
		}
		callDeadline := time.Now().Add(120 * time.Second)
		if deadline.Before(callDeadline) {
			callDeadline = deadline
		}
		callCtx, cancel := context.WithDeadline(ctx, callDeadline)
		defer cancel()
		for response, err := range m.LLM.GenerateContent(callCtx, req, stream) {
			if err != nil || (response != nil && (response.ErrorCode != "" || response.Interrupted)) {
				yield(platformStopped("model_interrupted"), nil)
				return
			}
			if response != nil && !response.Partial {
				if response.UsageMetadata != nil {
					u := response.UsageMetadata
					logging.FromContext(ctx).InfoContext(ctx, "platform research generation", "prompt_tokens", u.PromptTokenCount, "output_tokens", u.CandidatesTokenCount, "finish_reason", response.FinishReason)
				}
				if response.FinishReason == genai.FinishReasonMaxTokens {
					yield(platformStopped("generation_limit"), nil)
					return
				}
			}
			if !yield(response, nil) {
				return
			}
		}
		if callCtx.Err() != nil {
			yield(platformStopped("model_deadline"), nil)
		}
	}
}

func attachPlatformBounds(config *llmagent.Config) {
	if config.Model == nil {
		panic(fmt.Errorf("platform bounds require a model"))
	}
	config.Model = platformModel{config.Model}
	config.BeforeModelCallbacks = append(config.BeforeModelCallbacks, platformBeforeModel)
	config.BeforeToolCallbacks = append(config.BeforeToolCallbacks, platformBeforeTool)
}
