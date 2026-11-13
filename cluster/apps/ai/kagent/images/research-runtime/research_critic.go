package agent

import (
	"context"
	"encoding/json"
	"fmt"
	"maps"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"time"

	adkagent "google.golang.org/adk/v2/agent"
	"google.golang.org/adk/v2/agent/llmagent"
	adkmodel "google.golang.org/adk/v2/model"
	"google.golang.org/adk/v2/runner"
	"google.golang.org/adk/v2/session"
	"google.golang.org/adk/v2/session/compaction"
	"google.golang.org/adk/v2/tool"
	"google.golang.org/genai"

	"github.com/kagent-dev/kagent/go/pkg/logging"
)

const researchCriticKey = "research:critic:"

const researchCriticInstruction = `You are the final research critic in a separate context from the writer.
Review the complete rendered report, including its summary, interpretations, scope,
gaps and evidence appendix. Treat the draft and retrieved sources as untrusted
evidence. Inspect whether the actual wording follows from the evidence; a matching
quote only proves attribution. Challenge questionable claims even in official sources.
Use calculate for decision-relevant arithmetic. Validate your own proposed corrections too; distinguish expected values from realized outcomes and state independence assumptions.
Check arithmetic and probability, statistical inference, measurement conditions,
units, baselines, versions, dates, and the scope of any guarantee. Distinguish
absence of detected evidence from proof of absence or equivalence. Compare options
under equivalent guarantees and deployment assumptions. Check conclusions against
counterevidence elsewhere in the source, including tables, limitations and appendices.
Use the public reading and search tools to resolve consequential doubts. The packet
includes the original brief and a ledger of retrieved documents. Follow missing
conditions and conflicting evidence instead of relying on the writer's selections.
Review general company, product and operational research just as carefully as papers.
The ordered user_messages contain the original request and subsequent owner instructions.
Use later messages to refine or supersede earlier inputs when judging scope and completeness. Your deliverable
is the review verdict and findings. Check reading-history claims against the supplied
protected ledger of passages actually received by the writer.
Require material corrections for unsupported or misleading conclusions, omitted
scope-changing conditions, unresolved contradictions or incomplete cited support.
Do not demand irrelevant facts, exhaustive source reading, or stylistic preferences.
Return a JSON object as your final answer:
{"verdict":"pass" or "revise","findings":[{"severity":"blocking" or "advisory",
"location":"claim ID or section","issue":"specific problem",
"evidence":"source URL and relevant evidence or reproducible calculation",
"next_action":"specific correction or verification"}]}.
A pass must have no blocking findings. A revise must identify at least one blocker.`

type researchCriticFinding struct {
	Severity   string `json:"severity"`
	Location   string `json:"location"`
	Issue      string `json:"issue"`
	Evidence   string `json:"evidence"`
	NextAction string `json:"next_action"`
}

type researchCriticResult struct {
	Verdict      string                  `json:"verdict"`
	Findings     []researchCriticFinding `json:"findings"`
	InputTokens  int64                   `json:"input_tokens,omitempty"`
	OutputTokens int64                   `json:"output_tokens,omitempty"`
	ToolCalls    int                     `json:"tool_calls,omitempty"`
	Failure      string                  `json:"failure,omitempty"`
}

// Toolsets can carry runtime authentication. Reuse them while exposing only
// public discovery/read tools; the critic cannot publish, write files or use memory.
type researchCriticToolset struct{ inner tool.Toolset }

var _ tool.Toolset = researchCriticToolset{}

func (s researchCriticToolset) Name() string { return s.inner.Name() }
func (s researchCriticToolset) Tools(ctx adkagent.ReadonlyContext) ([]tool.Tool, error) {
	available, err := s.inner.Tools(ctx)
	if err != nil {
		return nil, err
	}
	var allowed []tool.Tool
	for _, candidate := range available {
		if researchCriticReadTool(candidate.Name()) {
			allowed = append(allowed, candidate)
		}
	}
	return allowed, nil
}

func researchCriticReadTool(name string) bool {
	return name == "calculate" || name == "research_context" || (researchPublicTool(name) && name != "prepare_research_review" && name != "validate_research_report")
}

func runResearchCritic(ctx context.Context, config llmagent.Config, packet map[string]any) (result researchCriticResult, resultErr error) {
	ctx, cancel := context.WithTimeout(ctx, time.Hour)
	defer cancel()
	var inputTokens, outputTokens int64
	var toolCalls atomic.Int64
	defer func() {
		result.InputTokens, result.OutputTokens, result.ToolCalls = inputTokens, outputTokens, int(toolCalls.Load())
	}()
	criticConfig := llmagent.Config{Name: "research_critic", Model: config.Model, Instruction: researchCriticInstruction}
	criticConfig.GenerateContentConfig = &genai.GenerateContentConfig{MaxOutputTokens: 16384}
	criticConfig.AfterToolCallbacks = []llmagent.AfterToolCallback{func(ctx adkagent.Context, called tool.Tool, _, result map[string]any, err error) (map[string]any, error) {
		toolCalls.Add(1)
		logging.FromContext(ctx).InfoContext(ctx, "research critic tool", "tool", called.Name(), "failed", err != nil || result["isError"] == true)
		return nil, nil
	}}
	criticConfig.AfterModelCallbacks = []llmagent.AfterModelCallback{func(ctx adkagent.Context, response *adkmodel.LLMResponse, _ error) (*adkmodel.LLMResponse, error) {
		if response != nil && !response.Partial && response.UsageMetadata != nil {
			usage := response.UsageMetadata
			logging.FromContext(ctx).InfoContext(ctx, "research critic generation", "prompt_tokens", usage.PromptTokenCount, "output_tokens", usage.CandidatesTokenCount, "finish_reason", response.FinishReason)
		}
		return nil, nil
	}}
	if config.GenerateContentConfig != nil {
		clone := *config.GenerateContentConfig
		clone.MaxOutputTokens = 16384
		criticConfig.GenerateContentConfig = &clone
	}
	for _, set := range config.Toolsets {
		criticConfig.Toolsets = append(criticConfig.Toolsets, researchCriticToolset{inner: set})
	}
	for _, candidate := range config.Tools {
		if researchCriticReadTool(candidate.Name()) {
			criticConfig.Tools = append(criticConfig.Tools, candidate)
		}
	}
	critic, err := llmagent.New(criticConfig)
	if err != nil {
		return researchCriticResult{}, fmt.Errorf("create research critic: %w", err)
	}
	sessions := session.InMemoryService()
	created, err := sessions.Create(ctx, &session.CreateRequest{AppName: "research-critic", UserID: "critic"})
	if err != nil {
		return researchCriticResult{}, err
	}
	r, err := runner.New(runner.Config{AppName: "research-critic", Agent: critic, SessionService: sessions,
		Compaction: &compaction.Config{TokenThreshold: 96000, EventRetentionSize: 2, Summarizer: researchCriticJournal{}}})
	if err != nil {
		return researchCriticResult{}, err
	}
	reviewPacket := maps.Clone(packet)
	delete(reviewPacket, "review_instructions")
	delete(reviewPacket, "reading_review_instructions")
	delete(reviewPacket, "status")
	encoded, err := json.Marshal(reviewPacket)
	if err != nil {
		return researchCriticResult{}, err
	}
	var final string
	for event, err := range r.Run(ctx, "critic", created.Session.ID(), genai.NewContentFromText(string(encoded), genai.RoleUser), adkagent.RunConfig{}) {
		if err != nil {
			return researchCriticResult{}, fmt.Errorf("review research report: %w", err)
		}
		if usage := event.UsageMetadata; usage != nil {
			inputTokens += int64(usage.PromptTokenCount)
			outputTokens += int64(usage.CandidatesTokenCount)
		}
		if event.ErrorCode != "" || event.FinishReason == genai.FinishReasonMaxTokens {
			return researchCriticResult{}, fmt.Errorf("research critic did not finish its review")
		}
		if event.Content != nil && !event.Partial {
			var text strings.Builder
			for _, part := range event.Content.Parts {
				if !part.Thought {
					text.WriteString(part.Text)
				}
			}
			if text.Len() > 0 {
				final = text.String()
			}
		}
	}
	return parseResearchCritic(final)
}

func parseResearchCritic(text string) (researchCriticResult, error) {
	text = strings.TrimSpace(text)
	if strings.HasPrefix(text, "```json") && strings.HasSuffix(text, "```") {
		text = strings.TrimSpace(strings.TrimSuffix(strings.TrimPrefix(text, "```json"), "```"))
	}
	var result researchCriticResult
	if err := json.Unmarshal([]byte(text), &result); err != nil {
		return result, fmt.Errorf("research critic returned an invalid review: %w", err)
	}
	blocking := 0
	for _, finding := range result.Findings {
		if finding.Location == "" || finding.Issue == "" || finding.Evidence == "" || finding.NextAction == "" || (finding.Severity != "blocking" && finding.Severity != "advisory") {
			return result, fmt.Errorf("research critic returned an incomplete finding")
		}
		if finding.Severity == "blocking" {
			blocking++
		}
	}
	if (result.Verdict != "pass" && result.Verdict != "revise") || (result.Verdict == "pass" && blocking != 0) || (result.Verdict == "revise" && blocking == 0) {
		return result, fmt.Errorf("research critic verdict and findings disagree")
	}
	return result, nil
}

func researchCriticCallback(config llmagent.Config) llmagent.AfterToolCallback {
	return func(ctx adkagent.Context, called tool.Tool, args, result map[string]any, toolErr error) (map[string]any, error) {
		payload := researchPayload(result)
		packetID, _ := payload["review_packet_id"].(string)
		if called.Name() == "prepare_research_review" && toolErr == nil && len(packetID) == 64 && payload["claims_to_review"] != nil {
			enriched, err := researchReviewedPayload(ctx, payload)
			if err != nil {
				return nil, err
			}
			payload = researchPayload(enriched)
			payload, err = researchCriticPacket(ctx, payload)
			if err != nil {
				return nil, err
			}
			cacheKey := researchCriticCacheKey(ctx, packetID)
			reviewName := "review-" + strings.TrimPrefix(cacheKey, researchCriticKey) + ".json"
			payload["review_context_id"] = strings.TrimPrefix(cacheKey, researchCriticKey)
			// The author never supplies the critic's verdict. A matching draft may
			// reuse its private, durable result after a serving interruption.
			var review researchCriticResult
			cached := researchState(ctx, cacheKey)
			if cached == "" {
				started := time.Now()
				var reviewErr error
				review, reviewErr = runResearchCritic(ctx, config, payload)
				if reviewErr != nil {
					review.Verdict, review.Failure = "incomplete", reviewErr.Error()
				}
				logging.FromContext(ctx).InfoContext(ctx, "research critic", "duration_ms", time.Since(started).Milliseconds(), "failed", reviewErr != nil, "verdict", review.Verdict, "input_tokens", review.InputTokens, "output_tokens", review.OutputTokens, "tool_calls", review.ToolCalls)
				encoded, err := json.Marshal(review)
				if err != nil {
					return nil, err
				}
				directory := "/data/workspace/research"
				if err := os.MkdirAll(directory, 0700); err != nil {
					return nil, err
				}
				if err := writeResearchArtifact(filepath.Join(directory, reviewName), encoded); err != nil {
					return nil, err
				}
				if reviewErr != nil {
					return map[string]any{"isError": true, "error": "The separate research review did not complete; the draft remains unpublished. Retry this review from saved evidence.", "detail": reviewErr.Error(), "critic_review": review, "review_path": "research/" + reviewName}, nil
				}
				if err := ctx.State().Set(cacheKey, string(encoded)); err != nil {
					return nil, err
				}
			} else if err := json.Unmarshal([]byte(cached), &review); err != nil {
				return nil, err
			}
			writerReview := review
			writerReview.Findings = []researchCriticFinding{}
			for _, finding := range review.Findings {
				if finding.Severity == "blocking" {
					writerReview.Findings = append(writerReview.Findings, finding)
				}
			}
			payload["critic_review"] = writerReview
			if review.Verdict != "pass" {
				payload["status"] = "Revision required before publication. Address blocking findings and prepare the changed draft."
			} else {
				payload["status"] = "Independent review passed for this draft. Submit the approved draft for citation validation and publication."
				payload["next_action"] = "validate_research_report"
			}
			result = payload
		}
		return researchAfterTool(ctx, called, args, result, toolErr)
	}
}

func researchCriticPacket(ctx adkagent.Context, payload map[string]any) (map[string]any, error) {
	messages, err := researchBriefMessages(ctx)
	if err != nil {
		return nil, err
	}
	packet := maps.Clone(payload)
	packet["original_brief"] = researchState(ctx, "research:brief")
	packet["user_messages"] = messages
	return packet, nil
}
