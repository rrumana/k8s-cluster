package agent

import (
	"bytes"
	"encoding/json"
	"log/slog"
	"strings"
	"testing"

	adkmodel "google.golang.org/adk/v2/model"
)

func TestResearchControlBoundaryDiagnostics(t *testing.T) {
	for _, tc := range []struct {
		name            string
		events          []*adkmodel.LLMResponse
		prefix, scanner string
		visible         int
		stop            bool
	}{
		{"raw", []*adkmodel.LLMResponse{controlEvent(` {"x":"SECRET"}`, true, false)}, "raw_object", "complete", len(` {"x":"SECRET"}`), false},
		{"fenced_split", []*adkmodel.LLMResponse{controlEvent("`", true, false), controlEvent("``json\nSECRET", true, false)}, "fence", "invalid", len("```json\nSECRET"), false},
		{"invalid", []*adkmodel.LLMResponse{controlEvent(`{"x":}`, true, false)}, "raw_object", "invalid", len(`{"x":}`), false},
		{"truncated", []*adkmodel.LLMResponse{controlEvent(`{"x":"SECRET`, true, false)}, "raw_object", "incomplete", len(`{"x":"SECRET`), false},
		{"thought_only", []*adkmodel.LLMResponse{controlEvent("SECRET", true, true)}, "empty", "incomplete", 0, false},
		{"thought_then_final", []*adkmodel.LLMResponse{controlEvent("SECRET", true, true), controlEvent(`{"x":1}`, false, false)}, "raw_object", "complete", len(`{"x":1}`), false},
		{"partial_then_final", []*adkmodel.LLMResponse{controlEvent(`{"x":`, true, false), controlEvent(`{"x":1}`, false, false)}, "raw_object", "complete", len(`{"x":1}`), false},
		{"consumer_cancel", []*adkmodel.LLMResponse{controlEvent("SECRET", true, false), controlEvent("unread", true, false)}, "other", "invalid", len("SECRET"), true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var logs bytes.Buffer
			old := slog.Default()
			slog.SetDefault(slog.New(slog.NewJSONHandler(&logs, nil)))
			defer slog.SetDefault(old)
			base := &scriptedControlModel{events: tc.events}
			for _, err := range (platformControlModel{base}).GenerateContent(t.Context(), &adkmodel.LLMRequest{}, true) {
				if err != nil {
					t.Fatal(err)
				}
				if tc.stop {
					break
				}
			}
			if !base.closed {
				t.Fatal("provider not closed")
			}
			var outcome map[string]any
			for _, line := range strings.Split(strings.TrimSpace(logs.String()), "\n") {
				var value map[string]any
				if json.Unmarshal([]byte(line), &value) == nil && value["msg"] == "control JSON boundary outcome" {
					outcome = value
				}
			}
			if outcome == nil || outcome["prefix"] != tc.prefix || outcome["scanner"] != tc.scanner || outcome["visible_bytes"] != float64(tc.visible) {
				t.Fatalf("unexpected diagnostic: %v", outcome)
			}
			if strings.Contains(logs.String(), "SECRET") {
				t.Fatal("model text leaked to logs")
			}
		})
	}
}

func TestResearchBoundaryDiagnosticsDoNotDoubleCountFinalAggregate(t *testing.T) {
	var d controlBoundaryDiagnostic
	d.observe(controlEvent(`{"x":`, true, false))
	d.observe(controlEvent(`{"x":1}`, false, false))
	if d.visibleBytes != len(`{"x":1}`) || d.prefix() != "raw_object" {
		t.Fatalf("aggregate was not used exactly once: %+v", d)
	}
}
