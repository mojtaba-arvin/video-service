package codec

import (
	"strings"
	"testing"
)

const image = "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
const smoke = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
const corpus = "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"

func testProfile(id, codec, encoder, path string, status Status, enabled bool, width, height, depth int) Profile {
	p := Profile{
		ID: id, CodecFamily: codec, Encoder: encoder, Path: path, Preset: "p5",
		Width: width, Height: height, BitDepth: depth, Chroma: "4:2:0",
		Status: status, Enabled: enabled, ImageIdentity: image,
		SmokeEvidenceSHA256: smoke, SmokeTestID: smoke,
		SmokeEvidenceCreatedAtUnix: 1900000000, SmokeEvidenceExpiresAtUnix: 1900003600,
		FFmpegVersion: "7.1.1", EncoderVersion: encoder + "-1.0",
		PixelFormat: map[int]string{8: "yuv420p", 10: "yuv420p10le", 12: "yuv420p12le"}[depth],
		Packaging:   "hls",
	}
	if status == StatusQualified || status == StatusEnabled {
		p.CorpusEvidenceSHA256 = corpus
	}
	if path == "hardware" {
		p.HardwareClass = "nvidia-l4"
		if status != StatusCandidate && status != StatusUnsupported {
			p.DeviceIdentity = "pci:0000:01:00.0"
			p.DriverVersion = "550.90"
			p.RuntimeVersion = "cuda-12.4"
		}
	}
	return p
}

func resolveAtFixedTime(catalog Catalog, request Request) (Resolution, error) {
	if request.NowUnix == 0 {
		request.NowUnix = 1900000001
	}
	return catalog.Resolve(request)
}

func TestVODQualityPrefersSoftwareAV1(t *testing.T) {
	catalog := Catalog{Profiles: []Profile{
		testProfile("h265", "hevc", "libx265", "software", StatusVerified, true, 1920, 1080, 8),
		testProfile("av1", "av1", "libsvtav1", "software", StatusVerified, true, 1920, 1080, 8),
	}}
	got, err := resolveAtFixedTime(catalog, Request{UseCase: UseCaseVODQuality, ImageIdentity: image})
	if err != nil {
		t.Fatal(err)
	}
	if got.Profile.Encoder != "libsvtav1" || got.FallbackReason != "" {
		t.Fatalf("unexpected: %#v", got)
	}
}

func TestLiveFallsBackToHEVCWhenAV1HardwareIsUnavailable(t *testing.T) {
	catalog := Catalog{Profiles: []Profile{
		testProfile("av1-candidate", "av1", "av1_nvenc", "hardware", StatusCandidate, false, 1920, 1080, 8),
		testProfile("hevc-verified", "hevc", "hevc_nvenc", "hardware", StatusVerified, true, 1920, 1080, 8),
	}}
	got, err := resolveAtFixedTime(catalog, Request{UseCase: UseCaseLive, ImageIdentity: image})
	if err != nil {
		t.Fatal(err)
	}
	if got.Profile.Encoder != "hevc_nvenc" || !strings.Contains(got.FallbackReason, "fallback") {
		t.Fatalf("unexpected: %#v", got)
	}
}

func TestExplicitAV1NeverSilentlyDowngrades(t *testing.T) {
	catalog := Catalog{Profiles: []Profile{
		testProfile("hevc", "hevc", "hevc_nvenc", "hardware", StatusVerified, true, 1920, 1080, 8),
		testProfile("av1-candidate", "av1", "av1_nvenc", "hardware", StatusCandidate, false, 1920, 1080, 8),
	}}
	_, err := resolveAtFixedTime(catalog, Request{UseCase: UseCaseLive, ExplicitCodec: "av1", ImageIdentity: image})
	if err == nil || !strings.Contains(err.Error(), "explicit codec") {
		t.Fatalf("expected explicit AV1 failure, got %v", err)
	}
}

func TestProductionRequiresEnabledAndQualifiedProfile(t *testing.T) {
	verified := testProfile("av1-verified", "av1", "libsvtav1", "software", StatusVerified, true, 1920, 1080, 8)
	catalog := Catalog{Profiles: []Profile{verified}}
	if _, err := resolveAtFixedTime(catalog, Request{UseCase: UseCaseVODQuality, Production: true, ImageIdentity: image}); err == nil {
		t.Fatal("verified-only profile must not be selected in production")
	}
	enabled := testProfile("av1-enabled", "av1", "libsvtav1", "software", StatusEnabled, true, 1920, 1080, 8)
	catalog = Catalog{Profiles: []Profile{enabled}}
	if _, err := resolveAtFixedTime(catalog, Request{UseCase: UseCaseVODQuality, Production: true, ImageIdentity: image}); err != nil {
		t.Fatal(err)
	}
}

func TestLegacyAndMaximumCompatibilityPolicies(t *testing.T) {
	catalog := Catalog{Profiles: []Profile{
		testProfile("av1", "av1", "libsvtav1", "software", StatusVerified, true, 1920, 1080, 8),
		testProfile("hevc", "hevc", "hevc_nvenc", "hardware", StatusVerified, true, 1920, 1080, 8),
		testProfile("h264", "h264", "h264_nvenc", "hardware", StatusVerified, true, 1920, 1080, 8),
	}}
	legacy, err := resolveAtFixedTime(catalog, Request{UseCase: UseCaseLegacyDevice, ImageIdentity: image})
	if err != nil {
		t.Fatal(err)
	}
	compat, err := resolveAtFixedTime(catalog, Request{UseCase: UseCaseMaxCompatibility, ImageIdentity: image})
	if err != nil {
		t.Fatal(err)
	}
	if legacy.Profile.Encoder != "hevc_nvenc" || compat.Profile.Encoder != "h264_nvenc" {
		t.Fatalf("unexpected matrix: %s %s", legacy.Profile.Encoder, compat.Profile.Encoder)
	}
}

func TestHDRRequiresTenBit4KAndPrefersHEVC(t *testing.T) {
	catalog := Catalog{Profiles: []Profile{
		testProfile("av1-1080", "av1", "av1_nvenc", "hardware", StatusVerified, true, 1920, 1080, 10),
		testProfile("hevc-4k", "hevc", "hevc_nvenc", "hardware", StatusVerified, true, 3840, 2160, 10),
	}}
	got, err := resolveAtFixedTime(catalog, Request{UseCase: UseCaseHDR4K, ImageIdentity: image})
	if err != nil {
		t.Fatal(err)
	}
	if got.Profile.Encoder != "hevc_nvenc" {
		t.Fatalf("expected HEVC 10-bit 4K, got %#v", got.Profile)
	}
}

func TestExplicitCodecPreservesUseCaseEncoderPreference(t *testing.T) {
	catalog := Catalog{Profiles: []Profile{
		testProfile("a-soft", "av1", "libsvtav1", "software", StatusVerified, true, 1920, 1080, 8),
		testProfile("z-hard", "av1", "av1_nvenc", "hardware", StatusVerified, true, 1920, 1080, 8),
	}}
	got, err := resolveAtFixedTime(catalog, Request{UseCase: UseCaseLive, ExplicitCodec: "av1", ImageIdentity: image})
	if err != nil {
		t.Fatal(err)
	}
	if got.Profile.Encoder != "av1_nvenc" {
		t.Fatalf("explicit live AV1 must preserve NVENC preference, got %s", got.Profile.Encoder)
	}
}

func TestHDRRejectsInvalidBitDepthAndDimensionsForAutomaticAndExplicitSelection(t *testing.T) {
	cases := []struct {
		name   string
		width  int
		height int
		depth  int
	}{
		{name: "8-bit 4K", width: 3840, height: 2160, depth: 8},
		{name: "below 4K width", width: 1920, height: 2160, depth: 10},
		{name: "below 4K height", width: 3840, height: 1080, depth: 10},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			catalog := Catalog{Profiles: []Profile{
				testProfile("hevc", "hevc", "hevc_nvenc", "hardware", StatusVerified, true, tc.width, tc.height, tc.depth),
			}}
			for _, explicit := range []string{"", "hevc"} {
				_, err := resolveAtFixedTime(catalog, Request{UseCase: UseCaseHDR4K, ExplicitCodec: explicit, ImageIdentity: image})
				if err == nil {
					t.Fatalf("expected HDR profile %dx%d %d-bit (explicit=%q) to be rejected", tc.width, tc.height, tc.depth, explicit)
				}
			}
		})
	}
	valid := Catalog{Profiles: []Profile{
		testProfile("hevc-4k-10bit", "hevc", "hevc_nvenc", "hardware", StatusVerified, true, 3840, 2160, 10),
	}}
	for _, explicit := range []string{"", "hevc"} {
		if _, err := resolveAtFixedTime(valid, Request{UseCase: UseCaseHDR4K, ExplicitCodec: explicit, ImageIdentity: image}); err != nil {
			t.Fatalf("valid 10-bit 4K control rejected (explicit=%q): %v", explicit, err)
		}
	}
}

func TestTenBitRequirementsAcceptHigherBitDepth(t *testing.T) {
	profile := testProfile("hevc-12bit", "hevc", "libx265", "software", StatusVerified, true, 3840, 2160, 12)
	catalog := Catalog{Profiles: []Profile{profile}}
	for _, request := range []Request{
		{UseCase: UseCaseHDR4K, ImageIdentity: image},
		{UseCase: UseCaseHDR4K, RequireTenBit: true, ImageIdentity: image},
		{UseCase: UseCaseVODQuality, RequireTenBit: true, ImageIdentity: image},
	} {
		if _, err := resolveAtFixedTime(catalog, request); err != nil {
			t.Fatalf("at-least-10-bit profile rejected for request %#v: %v", request, err)
		}
	}
}

func TestEncoderBitDepthLimits(t *testing.T) {
	cases := []struct {
		name      string
		codec     string
		encoder   string
		path      string
		bitDepth  int
		wantError bool
	}{
		{name: "SVT-AV1 12-bit is unsupported", codec: "av1", encoder: "libsvtav1", path: "software", bitDepth: 12, wantError: true},
		{name: "NVENC AV1 12-bit is unsupported", codec: "av1", encoder: "av1_nvenc", path: "hardware", bitDepth: 12, wantError: true},
		{name: "NVENC HEVC 12-bit is not assumed", codec: "hevc", encoder: "hevc_nvenc", path: "hardware", bitDepth: 12, wantError: true},
		{name: "H.264 10-bit is unsupported", codec: "h264", encoder: "libx264", path: "software", bitDepth: 10, wantError: true},
		{name: "x265 HEVC 12-bit is supported", codec: "hevc", encoder: "libx265", path: "software", bitDepth: 12},
		{name: "SVT-AV1 10-bit is supported", codec: "av1", encoder: "libsvtav1", path: "software", bitDepth: 10},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			profile := testProfile(
				"bit-depth-profile",
				tc.codec,
				tc.encoder,
				tc.path,
				StatusVerified,
				true,
				3840,
				2160,
				tc.bitDepth,
			)
			err := profile.Validate()
			if tc.wantError && err == nil {
				t.Fatal("expected unsupported encoder bit depth to be rejected")
			}
			if !tc.wantError && err != nil {
				t.Fatalf("supported encoder bit depth rejected: %v", err)
			}
		})
	}
}

func TestFutureSmokeEvidenceIsRejected(t *testing.T) {
	profile := testProfile("av1", "av1", "libsvtav1", "software", StatusVerified, true, 1920, 1080, 8)
	profile.SmokeEvidenceCreatedAtUnix = 1900000002
	catalog := Catalog{Profiles: []Profile{profile}}
	_, err := resolveAtFixedTime(catalog, Request{UseCase: UseCaseVODQuality, ImageIdentity: image})
	if err == nil {
		t.Fatal("future-dated smoke evidence must not be selected")
	}
}

func TestStaleSmokeEvidenceIsRejected(t *testing.T) {
	profile := testProfile("av1", "av1", "libsvtav1", "software", StatusVerified, true, 1920, 1080, 8)
	catalog := Catalog{Profiles: []Profile{profile}}
	_, err := resolveAtFixedTime(catalog, Request{UseCase: UseCaseVODQuality, ImageIdentity: image, NowUnix: profile.SmokeEvidenceExpiresAtUnix})
	if err == nil {
		t.Fatal("expired smoke evidence must not be selected")
	}
}

func TestVerifiedProfileRequiresCompleteSmokeAndToolchainEvidence(t *testing.T) {
	profile := testProfile("av1", "av1", "libsvtav1", "software", StatusVerified, true, 1920, 1080, 8)
	cases := []struct {
		name   string
		mutate func(*Profile)
	}{
		{"missing smoke test ID", func(p *Profile) { p.SmokeTestID = "" }},
		{"missing expiry", func(p *Profile) { p.SmokeEvidenceExpiresAtUnix = 0 }},
		{"excessive evidence lifetime", func(p *Profile) { p.SmokeEvidenceExpiresAtUnix = p.SmokeEvidenceCreatedAtUnix + 3601 }},
		{"missing FFmpeg version", func(p *Profile) { p.FFmpegVersion = "" }},
		{"missing encoder version", func(p *Profile) { p.EncoderVersion = "" }},
		{"pixel format mismatch", func(p *Profile) { p.PixelFormat = "yuv420p10le" }},
		{"missing packaging", func(p *Profile) { p.Packaging = "" }},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			candidate := profile
			tc.mutate(&candidate)
			if err := candidate.Validate(); err == nil {
				t.Fatal("incomplete evidence must be rejected")
			}
		})
	}
}

func TestRequestMustMatchExactRuntimeEvidenceWhenSupplied(t *testing.T) {
	profile := testProfile("av1", "av1", "libsvtav1", "software", StatusVerified, true, 1920, 1080, 8)
	catalog := Catalog{Profiles: []Profile{profile}}
	_, err := resolveAtFixedTime(catalog, Request{
		UseCase: UseCaseVODQuality, ImageIdentity: image,
		FFmpegVersion: "6.1.2", EncoderVersion: profile.EncoderVersion,
		PixelFormat: profile.PixelFormat, Packaging: profile.Packaging,
	})
	if err == nil {
		t.Fatal("mismatched FFmpeg evidence must not be selected")
	}
}

func TestVerifiedHardwareProfileRequiresDeviceDriverAndRuntime(t *testing.T) {
	profile := testProfile("av1-hardware", "av1", "av1_nvenc", "hardware", StatusVerified, true, 1920, 1080, 8)
	profile.DeviceIdentity = ""
	if err := profile.Validate(); err == nil {
		t.Fatal("hardware profile without device identity must be rejected")
	}
}

func TestQualifiedProfileRequiresCorpusEvidence(t *testing.T) {
	profile := testProfile("av1", "av1", "libsvtav1", "software", StatusQualified, true, 1920, 1080, 8)
	profile.CorpusEvidenceSHA256 = ""
	if err := profile.Validate(); err == nil {
		t.Fatal("qualified profile without corpus evidence must be rejected")
	}
}

func TestCatalogRejectsMismatchedEncoderAndEnabledCandidate(t *testing.T) {
	profile := testProfile("wrong", "hevc", "av1_nvenc", "hardware", StatusVerified, true, 1920, 1080, 8)
	if err := profile.Validate(); err == nil {
		t.Fatal("mismatched encoder family must fail")
	}
	profile = testProfile("candidate", "av1", "av1_nvenc", "hardware", StatusCandidate, true, 1920, 1080, 8)
	if err := profile.Validate(); err == nil {
		t.Fatal("candidate cannot be enabled")
	}
}

func TestStaleImageProfilesAreNotSelected(t *testing.T) {
	catalog := Catalog{Profiles: []Profile{
		testProfile("av1", "av1", "libsvtav1", "software", StatusVerified, true, 1920, 1080, 8),
	}}
	_, err := resolveAtFixedTime(catalog, Request{
		UseCase:       UseCaseVODQuality,
		ImageIdentity: "sha256:dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd",
	})
	if err == nil {
		t.Fatal("profile evidence from another image must not be selected")
	}
}
