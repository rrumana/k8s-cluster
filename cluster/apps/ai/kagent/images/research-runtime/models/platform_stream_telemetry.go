package models

import (
	"context"
	"errors"
	"log/slog"
	"time"

	"github.com/google/uuid"
)

type platformTurnContextKey struct{}
type platformControlContextKey struct{}

// WithPlatformControl enables safe telemetry for tool-free platform calls,
// which have no investigator reservation identifier.
func WithPlatformControl(ctx context.Context) context.Context {
	return context.WithValue(ctx, platformControlContextKey{}, true)
}

// WithPlatformTurn accepts only a runtime-generated reservation UUID. It never
// serializes the identifier into a provider request.
func WithPlatformTurn(ctx context.Context, turn string) context.Context {
	if _, err := uuid.Parse(turn); err != nil {
		return ctx
	}
	return context.WithValue(ctx, platformTurnContextKey{}, turn)
}

// PlatformTurn returns the private runtime correlation ID, never model input.
func PlatformTurn(ctx context.Context) string {
	turn, _ := ctx.Value(platformTurnContextKey{}).(string)
	return turn
}

type platformStreamTelemetry struct {
	ctx                                                                                             context.Context
	turn                                                                                            string
	control                                                                                         bool
	start, firstWire, firstDelta, lastDelta                                                         time.Time
	wireChunks, reasoningDeltas, reasoningBytes, contentDeltas, contentBytes, toolDeltas, toolBytes int
	finish                                                                                          string
	consumerStopped                                                                                 bool
}

func newPlatformStreamTelemetry(ctx context.Context) *platformStreamTelemetry {
	turn := PlatformTurn(ctx)
	control, _ := ctx.Value(platformControlContextKey{}).(bool)
	return &platformStreamTelemetry{ctx: ctx, turn: turn, control: control, start: time.Now()}
}
func (s *platformStreamTelemetry) wire() {
	now := time.Now()
	if s.firstWire.IsZero() {
		s.firstWire = now
	}
	s.wireChunks++
}
func (s *platformStreamTelemetry) progress() {
	now := time.Now()
	if s.firstDelta.IsZero() {
		s.firstDelta = now
	}
	s.lastDelta = now
}
func (s *platformStreamTelemetry) completed(finish string, streamErr error) {
	if s.turn == "" && !s.control {
		return
	}
	category := "normal"
	switch {
	case errors.Is(s.ctx.Err(), context.DeadlineExceeded):
		category = "deadline"
	case errors.Is(s.ctx.Err(), context.Canceled) || s.consumerStopped:
		category = "cancel"
	case streamErr != nil || finish == "" || finish == "error":
		category = "provider"
	}
	// The provider controls finish_reason. Log only a bounded known vocabulary.
	switch finish {
	case "stop", "length", "tool_calls", "content_filter":
		s.finish = finish
	default:
		s.finish = "unknown"
	}
	now := time.Now()
	firstWireMillis, firstDeltaMillis, lastDeltaAgeMillis := int64(-1), int64(-1), int64(-1)
	if !s.firstWire.IsZero() {
		firstWireMillis = s.firstWire.Sub(s.start).Milliseconds()
	}
	if !s.firstDelta.IsZero() {
		firstDeltaMillis = s.firstDelta.Sub(s.start).Milliseconds()
		lastDeltaAgeMillis = now.Sub(s.lastDelta).Milliseconds()
	}
	slog.Info("platform model stream", "turn_id", s.turn, "category", category, "elapsed_ms", now.Sub(s.start).Milliseconds(), "first_wire_ms", firstWireMillis, "first_delta_ms", firstDeltaMillis, "last_delta_age_ms", lastDeltaAgeMillis, "wire_chunks", s.wireChunks, "reasoning_deltas", s.reasoningDeltas, "reasoning_bytes", s.reasoningBytes, "content_deltas", s.contentDeltas, "content_bytes", s.contentBytes, "tool_argument_deltas", s.toolDeltas, "tool_argument_bytes", s.toolBytes, "finish_reason", s.finish)
}
