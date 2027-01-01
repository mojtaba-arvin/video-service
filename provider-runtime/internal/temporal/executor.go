package temporal

import (
	"context"
	"errors"
	"fmt"

	"github.com/mojtaba-arvin/video-service/provider-runtime/internal/temporal/queues"
	sdktemporal "go.temporal.io/sdk/temporal"
)

// NodeHandler performs one allow-listed provider operation. Implementations
// own their durable Attempt/cgroup/artifact boundaries; the registry only
// selects the implementation and never interprets caller-supplied commands.
type NodeHandler func(context.Context, NodeRequest) (NodeResult, error)

// ActivityRegistry is the production NodeExecutor composition point. It
// rejects unknown operations at construction and missing handlers at runtime,
// rather than silently routing work to a generic or legacy executor.
type ActivityRegistry struct {
	handlers map[string]NodeHandler
}

func NewActivityRegistry(handlers map[string]NodeHandler) (*ActivityRegistry, error) {
	if len(handlers) == 0 {
		return nil, errors.New("at least one provider Activity handler is required")
	}
	registered := make(map[string]NodeHandler, len(handlers))
	for operation, handler := range handlers {
		if _, err := queues.QueueForOperation(operation); err != nil {
			return nil, fmt.Errorf("register provider Activity handler: %w", err)
		}
		if handler == nil {
			return nil, fmt.Errorf("provider Activity handler for %q is nil", operation)
		}
		registered[operation] = handler
	}
	return &ActivityRegistry{handlers: registered}, nil
}

// Execute implements NodeExecutor and preserves the immutable operation
// vocabulary. A missing implementation is a non-retryable configuration
// error: retrying the same task cannot make an unregistered handler appear.
func (r *ActivityRegistry) Execute(ctx context.Context, request NodeRequest) (NodeResult, error) {
	if r == nil {
		return NodeResult{}, errors.New("provider Activity registry is required")
	}
	if err := request.Envelope.Validate(); err != nil {
		return NodeResult{}, sdktemporal.NewNonRetryableApplicationError(
			"invalid provider Workflow envelope", "INVALID_ENVELOPE", err,
		)
	}
	if request.Node.NodeID == "" {
		return NodeResult{}, sdktemporal.NewNonRetryableApplicationError(
			"provider Activity node identity is required", "INVALID_ACTIVITY_NODE", nil,
		)
	}
	if _, err := queues.QueueForOperation(request.Node.Operation); err != nil {
		return NodeResult{}, sdktemporal.NewNonRetryableApplicationError(
			"unsupported provider Activity operation", "UNSUPPORTED_EXECUTION_PLAN_OPERATION", err,
		)
	}
	handler, exists := r.handlers[request.Node.Operation]
	if !exists {
		return NodeResult{}, sdktemporal.NewNonRetryableApplicationError(
			"provider Activity handler is not registered", "PROVIDER_ACTIVITY_HANDLER_UNAVAILABLE",
			fmt.Errorf("no handler registered for operation %q", request.Node.Operation),
		)
	}
	return handler(ctx, request)
}
