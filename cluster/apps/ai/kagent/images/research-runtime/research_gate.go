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
	"google.golang.org/adk/v2/agent/llmagent"
	adkmodel "google.golang.org/adk/v2/model"
	"google.golang.org/adk/v2/tool"
	"google.golang.org/genai"
)

const researchReceiptsKey = "research:passages"
const researchApprovedKey = "research:approved_invocation"
const researchReportKey = "research:report"
const researchActiveKey = "research:active_invocation"

func researchText(text string) *adkmodel.LLMResponse {
	return &adkmodel.LLMResponse{TurnComplete: true, Content: &genai.Content{Role: "model", Parts: []*genai.Part{{Text: text}}}}
}

func researchState(ctx adkagent.Context, key string) string {
	value, err := ctx.State().Get(key)
	if err != nil {
		return ""
	}
	text, _ := value.(string)
	return text
}

// Stateful data lives in the Actor's native session store, not a shared MCP
// database or a caller-selected task ID. File tools cannot reach that store.
func researchBeforeTool(ctx adkagent.Context, t tool.Tool, args map[string]any) (map[string]any, error) {
	key := "file_path"
	switch t.Name() {
	case "list_files", "grep_file":
		key = "path"
	case "read_file", "write_file", "edit_file":
	default:
		return nil, nil
	}
	path, _ := args[key].(string)
	if path == "" {
		return nil, nil
	}
	if err := researchWorkspacePath("/data/workspace", path); err != nil {
		return map[string]any{"isError": true, "error": err.Error()}, nil
	}
	return nil, nil
}

func researchWorkspacePath(workspace, path string) error {
	if !filepath.IsAbs(path) {
		path = filepath.Join(workspace, path)
	}
	clean := filepath.Clean(path)
	if clean != workspace && !strings.HasPrefix(clean, workspace+"/") {
		return fmt.Errorf("research file operations must stay in the session workspace")
	}
	// Built-in tools create this directory lazily. The boundary must prepare it
	// before checking missing descendants, rather than rejecting its parent.
	if err := os.MkdirAll(workspace, 0700); err != nil {
		return err
	}
	root, err := filepath.EvalSymlinks(workspace)
	if err != nil {
		return err
	}
	for probe := clean; ; probe = filepath.Dir(probe) {
		resolved, err := filepath.EvalSymlinks(probe)
		if err == nil {
			if resolved != root && !strings.HasPrefix(resolved, root+"/") {
				return fmt.Errorf("workspace path resolves outside the session workspace")
			}
			return nil
		}
		if !os.IsNotExist(err) {
			return fmt.Errorf("resolve research path: %w", err)
		}
		if filepath.Dir(probe) == probe {
			return fmt.Errorf("cannot resolve workspace path")
		}
	}
}

func researchPayload(result map[string]any) map[string]any {
	if output, ok := result["output"].(string); ok {
		var decoded map[string]any
		if json.Unmarshal([]byte(output), &decoded) == nil {
			return decoded
		}
	}
	return result
}

func researchAfterTool(ctx adkagent.Context, t tool.Tool, args, result map[string]any, toolErr error) (map[string]any, error) {
	if toolErr != nil {
		return nil, nil
	}
	payload := researchPayload(result)
	if payload["error"] != nil || payload["isError"] == true {
		return nil, nil
	}
	name := t.Name()
	public := map[string]bool{"search_public_web": true, "search_papers": true, "get_papers": true, "trending_papers": true, "read_public_url": true, "read_paper": true, "open_document": true, "paper_outline": true, "read_document": true, "find_in_document": true}
	if public[name] {
		if err := ctx.State().Set(researchActiveKey, ctx.InvocationID()); err != nil {
			return nil, err
		}
	}
	receipts := map[string]bool{}
	if previous := researchState(ctx, researchReceiptsKey); previous != "" {
		if err := json.Unmarshal([]byte(previous), &receipts); err != nil {
			return nil, fmt.Errorf("decode research receipts: %w", err)
		}
	}
	add := func(p map[string]any) {
		id, _ := p["passage_id"].(string)
		if strings.HasPrefix(id, "pass_") && len(id) == 69 {
			receipts[id] = true
		}
	}
	if name == "read_document" {
		add(payload)
	}
	if name == "find_in_document" {
		if matches, ok := payload["matches"].([]any); ok {
			for _, match := range matches {
				if item, ok := match.(map[string]any); ok {
					add(item)
				}
			}
		}
	}
	if len(receipts) > 4096 {
		return nil, fmt.Errorf("research evidence index needs a checkpoint before accepting further passages")
	}
	if name == "read_document" || name == "find_in_document" {
		data, err := json.Marshal(receipts)
		if err != nil {
			return nil, err
		}
		if err := ctx.State().Set(researchReceiptsKey, string(data)); err != nil {
			return nil, err
		}
	}
	if name != "validate_research_report" || payload["valid"] != true {
		return nil, nil
	}
	ids, ok := payload["used_passage_ids"].([]any)
	if !ok || len(ids) == 0 {
		return map[string]any{"isError": true, "error": "Validated report has no passage receipts"}, nil
	}
	for _, item := range ids {
		id, ok := item.(string)
		if !ok || !receipts[id] {
			return map[string]any{"isError": true, "error": "Report cites a passage not returned to this session; read it before publication"}, nil
		}
	}
	markdown, ok := payload["markdown"].(string)
	if !ok || len(markdown) == 0 || len(markdown) > 256*1024 {
		return nil, fmt.Errorf("invalid rendered research report")
	}
	expected, _ := payload["report_sha256"].(string)
	sum := sha256.Sum256([]byte(markdown))
	if expected != hex.EncodeToString(sum[:]) {
		return nil, fmt.Errorf("rendered research report checksum mismatch")
	}
	directory := "/data/workspace/research"
	if err := os.MkdirAll(directory, 0700); err != nil {
		return nil, err
	}
	target := filepath.Join(directory, "report-"+expected+".md")
	// The report is also delivered in full in the authenticated conversation.
	// Never promise a public download URL for a sandbox path.
	if err := os.WriteFile(target, []byte(markdown), 0600); err != nil {
		return nil, err
	}
	if err := ctx.State().Set(researchReportKey, markdown); err != nil {
		return nil, err
	}
	if err := ctx.State().Set(researchApprovedKey, ctx.InvocationID()); err != nil {
		return nil, err
	}
	return map[string]any{"valid": true, "report_sha256": expected, "saved_path": target, "notice": "The validated report will be delivered directly; publication is complete."}, nil
}

func researchBeforeModel(ctx adkagent.Context, req *adkmodel.LLMRequest) (*adkmodel.LLMResponse, error) {
	if researchState(ctx, researchApprovedKey) == ctx.InvocationID() {
		report := researchState(ctx, researchReportKey)
		if report != "" {
			return researchText(report), nil
		}
	}
	return nil, nil
}

func researchAfterModel(ctx adkagent.Context, response *adkmodel.LLMResponse, modelErr error) (*adkmodel.LLMResponse, error) {
	if modelErr != nil || response == nil {
		return nil, modelErr
	}
	if response.Partial {
		// The provider supplies a complete final event. Buffer its text until the
		// finish reason and publication status are known; raw partial tool syntax
		// must never be displayed as a finished report.
		replacement := *response
		replacement.Content = nil
		return &replacement, nil
	}
	if response.FinishReason == genai.FinishReasonMaxTokens {
		return researchText("Research paused because a model generation reached its output allowance. Completed tool results and workspace progress remain available. Continue with smaller report sections or a narrower next action."), nil
	}
	if response.Content == nil {
		return nil, nil
	}
	for _, part := range response.Content.Parts {
		if part.FunctionCall != nil {
			return nil, nil
		}
	}
	if researchState(ctx, researchActiveKey) == ctx.InvocationID() && researchState(ctx, researchApprovedKey) != ctx.InvocationID() {
		return researchText("Research is incomplete: the report has not passed evidence validation. Retrieved passages and workspace progress are preserved. Continue the investigation or request an explicitly partial report with its remaining gaps."), nil
	}
	return nil, nil
}

func attachResearchGate(config *llmagent.Config) {
	config.BeforeToolCallbacks = append(config.BeforeToolCallbacks, researchBeforeTool)
	config.AfterToolCallbacks = append(config.AfterToolCallbacks, researchAfterTool)
	config.BeforeModelCallbacks = append(config.BeforeModelCallbacks, researchBeforeModel)
	config.AfterModelCallbacks = append(config.AfterModelCallbacks, researchAfterModel)
}
