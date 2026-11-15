package agent

import "github.com/kagent-dev/kagent/go/core/pkg/env"

var researchReportGate = env.RegisterBoolVar("KAGENT_RESEARCH_REPORT_GATE", false, "Preserve research evidence and require validated publication.", env.ComponentAgentRuntime)
var researchCriticEnabled = env.RegisterBoolVar("KAGENT_RESEARCH_CRITIC", false, "Require a separate context critic to approve the rendered research report.", env.ComponentAgentRuntime)
var platformBoundsEnabled = env.RegisterBoolVar("KAGENT_PLATFORM_BOUNDS", false, "Enforce durable platform research model reservations and bounded slices.", env.ComponentAgentRuntime)
