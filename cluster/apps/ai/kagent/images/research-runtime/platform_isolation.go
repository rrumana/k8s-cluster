package agent

import (
	"context"
	"errors"
	"iter"
	"os"

	"google.golang.org/adk/v2/agent/llmagent"
	adkmodel "google.golang.org/adk/v2/model"
)

func platformControlMode() bool { return os.Getenv("KAGENT_PLATFORM_CONTROL") == "1" }

// Isolation is opt-in to dedicated platform harnesses; ordinary Kagent agents
// and the native research harness retain their existing tools.
func isolatePlatformTools(cfg *llmagent.Config) error {
	control := platformControlMode()
	mcpOnly := os.Getenv("KAGENT_PLATFORM_MCP_ONLY") == "1"
	if control && mcpOnly {
		return errors.New("conflicting platform tool isolation modes")
	}
	if !control && !mcpOnly {
		return nil
	}
	cfg.Tools = nil
	cfg.SubAgents = nil
	if control {
		cfg.Toolsets = nil
		cfg.Model = platformControlModel{cfg.Model}
	}
	return nil
}

// A provider must not cause a second model turn or execute an undeclared
// function by emitting a tool call despite the tool-free request.
type platformControlModel struct{ adkmodel.LLM }

func (m platformControlModel) GenerateContent(ctx context.Context, req *adkmodel.LLMRequest, stream bool) iter.Seq2[*adkmodel.LLMResponse, error] {
	req.Tools = nil
	if req.Config != nil {
		req.Config.Tools = nil
		req.Config.ToolConfig = nil
	}
	return func(yield func(*adkmodel.LLMResponse, error) bool) {
		for response, err := range m.LLM.GenerateContent(ctx, req, stream) {
			if response != nil && response.Content != nil {
				for _, part := range response.Content.Parts {
					if part != nil && part.FunctionCall != nil {
						yield(nil, errors.New("control model emitted a function call"))
						return
					}
				}
			}
			if !yield(response, err) {
				return
			}
		}
	}
}
