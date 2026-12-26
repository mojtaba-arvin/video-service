package schemas

import _ "embed"

//go:embed provider-plan-outputs-v2.schema.json
var providerPlanOutputsV2 []byte

// ProviderPlanOutputsV2 returns a detached copy of the canonical v2 schema.
func ProviderPlanOutputsV2() []byte {
	return append([]byte(nil), providerPlanOutputsV2...)
}
