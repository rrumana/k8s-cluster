package agent

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"iter"
	"log/slog"
	"os"

	"github.com/kagent-dev/kagent/go/adk/pkg/models"
	"google.golang.org/adk/v2/agent/llmagent"
	adkmodel "google.golang.org/adk/v2/model"
	"google.golang.org/genai"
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
		callCtx, cancel := context.WithCancel(ctx)
		defer cancel()
		callCtx = models.WithPlatformControl(callCtx)
		var scan controlJSONScanner
		var diagnostic controlBoundaryDiagnostic
		defer func() {
			slog.Info("control JSON boundary outcome", "prefix", diagnostic.prefix(), "scanner", diagnostic.state(), "visible_bytes", diagnostic.visibleBytes)
		}()
		var pending []*adkmodel.LLMResponse
		var finalResponse *adkmodel.LLMResponse
		pendingBytes := 0
		passthrough := false
		flush := func() bool {
			for _, item := range pending {
				if !yield(item, nil) {
					return false
				}
			}
			pending = nil
			return true
		}
	outer:
		for response, err := range m.LLM.GenerateContent(callCtx, req, stream) {
			diagnostic.observe(response)
			if response != nil && response.Content != nil {
				for _, part := range response.Content.Parts {
					if part != nil && part.FunctionCall != nil {
						yield(nil, errors.New("control model emitted a function call"))
						return
					}
				}
			}
			if err != nil || response == nil || response.ErrorCode != "" {
				if !flush() {
					return
				}
				if !yield(response, err) {
					return
				}
				continue
			}
			if passthrough {
				if !yield(response, nil) {
					return
				}
				continue
			}
			// A nonpartial ADK response is the complete aggregate, not a delta.
			if !response.Partial {
				scan = controlJSONScanner{}
			}
			pending = append(pending, response)
			if response.Content != nil {
				for _, part := range response.Content.Parts {
					if part == nil {
						continue
					}
					pendingBytes += len(part.Text)
					if pendingBytes > 8*1024*1024 {
						diagnostic.invalid = true
						passthrough = true
						break
					}
					if part.Thought || part.Text == "" {
						continue
					}
					object, done, invalid := scan.add(part.Text)
					if done {
						diagnostic.complete = true
						slog.Info("control JSON boundary completed", "bytes", len(object))
						// Stop the underlying HTTP stream before exposing the final event.
						cancel()
						final := *response
						final.Partial, final.TurnComplete = false, true
						final.FinishReason = genai.FinishReasonStop
						final.Content = &genai.Content{Role: string(genai.RoleModel), Parts: []*genai.Part{{Text: object}}}
						finalResponse = &final
						break outer
					}
					if invalid {
						diagnostic.invalid = true
						passthrough = true
						break
					}
				}
			}
			if passthrough || !response.Partial {
				if !flush() {
					return
				}
				pendingBytes = 0
			}
		}
		if finalResponse != nil {
			yield(finalResponse, nil)
			return
		}
		flush()
	}
}

// Diagnostics hold only byte counts and a finite prefix classifier, never text.
// Partial responses are deltas; a later nonpartial aggregate replaces their
// visible count and prefix. Thought parts are never inspected or counted.
type controlBoundaryDiagnostic struct {
	visibleBytes      int
	prefixState       uint8
	complete, invalid bool
}

func (d *controlBoundaryDiagnostic) observe(response *adkmodel.LLMResponse) {
	if response == nil || response.Content == nil {
		return
	}
	if !response.Partial {
		d.visibleBytes = 0
		d.prefixState = 0
	}
	for _, part := range response.Content.Parts {
		if part == nil || part.Thought {
			continue
		}
		d.visibleBytes += len(part.Text)
		for i := 0; i < len(part.Text) && d.prefixState < 3; i++ {
			c := part.Text[i]
			switch d.prefixState {
			case 0:
				if c == ' ' || c == '\t' || c == '\n' || c == '\r' {
					continue
				}
				if c == '{' {
					d.prefixState = 4
				} else if c == '`' {
					d.prefixState = 1
				} else {
					d.prefixState = 5
				}
			case 1, 2:
				if c == '`' {
					d.prefixState++
				} else {
					d.prefixState = 5
				}
			}
		}
	}
}
func (d *controlBoundaryDiagnostic) prefix() string {
	switch d.prefixState {
	case 0:
		return "empty"
	case 3:
		return "fence"
	case 4:
		return "raw_object"
	default:
		return "other"
	}
}
func (d *controlBoundaryDiagnostic) state() string {
	if d.complete {
		return "complete"
	}
	if d.invalid {
		return "invalid"
	}
	return "incomplete"
}

// controlJSONScanner inspects each UTF-8 byte once. Only JSON whitespace may
// precede the root; bracket characters within strings and escapes are ignored.
// Invalid, oversized, and truncated responses retain the original stream.
type controlJSONScanner struct {
	buf                      []byte
	stack                    []byte
	started, quoted, escaped bool
}

func (s *controlJSONScanner) add(text string) (string, bool, bool) {
	for i := 0; i < len(text); i++ {
		c := text[i]
		if !s.started {
			if c == ' ' || c == '\n' || c == '\r' || c == '\t' {
				continue
			}
			if c != '{' {
				return "", false, true
			}
			s.started = true
		}
		s.buf = append(s.buf, c)
		if len(s.buf) > 8*1024*1024 {
			return "", false, true
		}
		if s.quoted {
			if s.escaped {
				s.escaped = false
			} else if c == '\\' {
				s.escaped = true
			} else if c == '"' {
				s.quoted = false
			}
			continue
		}
		switch c {
		case '"':
			s.quoted = true
		case '{', '[':
			s.stack = append(s.stack, c)
		case '}', ']':
			if len(s.stack) == 0 || (c == '}' && s.stack[len(s.stack)-1] != '{') || (c == ']' && s.stack[len(s.stack)-1] != '[') {
				return "", false, true
			}
			s.stack = s.stack[:len(s.stack)-1]
			if len(s.stack) == 0 {
				if !json.Valid(s.buf) || !bytes.HasPrefix(s.buf, []byte("{")) {
					return "", false, true
				}
				return string(s.buf), true, false
			}
		}
	}
	return "", false, false
}
