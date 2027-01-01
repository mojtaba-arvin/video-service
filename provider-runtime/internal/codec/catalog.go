package codec

import (
	"errors"
	"fmt"
	"regexp"
	"sort"
	"strings"
	"time"
)

type Status string

const (
	StatusCandidate   Status = "candidate"
	StatusVerified    Status = "verified"
	StatusQualified   Status = "qualified"
	StatusEnabled     Status = "enabled"
	StatusUnsupported Status = "unsupported"
)

type UseCase string

const (
	UseCaseLive             UseCase = "live"
	UseCaseVODQuality       UseCase = "vod_quality"
	UseCaseLegacyDevice     UseCase = "legacy_device"
	UseCaseMaxCompatibility UseCase = "max_compatibility"
	UseCaseHDR4K            UseCase = "hdr_4k"
)

var imageDigestPattern = regexp.MustCompile(`^sha256:[0-9a-f]{64}$`)
var evidenceDigestPattern = regexp.MustCompile(`^[0-9a-f]{64}$`)

type Profile struct {
	ID                         string
	CodecFamily                string
	Encoder                    string
	Path                       string
	Preset                     string
	Width                      int
	Height                     int
	BitDepth                   int
	Chroma                     string
	Status                     Status
	Enabled                    bool
	ImageIdentity              string
	SmokeEvidenceSHA256        string
	SmokeTestID                string
	SmokeEvidenceCreatedAtUnix int64
	SmokeEvidenceExpiresAtUnix int64
	FFmpegVersion              string
	EncoderVersion             string
	PixelFormat                string
	Packaging                  string
	CorpusEvidenceSHA256       string
	HardwareClass              string
	DeviceIdentity             string
	DriverVersion              string
	RuntimeVersion             string
}

func (p Profile) Validate() error {
	if strings.TrimSpace(p.ID) == "" || len(p.ID) > 128 {
		return errors.New("profile ID is required and must be at most 128 characters")
	}
	if p.CodecFamily != "av1" && p.CodecFamily != "hevc" && p.CodecFamily != "h264" {
		return fmt.Errorf("unsupported codec family %q", p.CodecFamily)
	}
	if strings.TrimSpace(p.Encoder) == "" || len(p.Encoder) > 64 {
		return errors.New("encoder identity is required")
	}
	if p.Path != "software" && p.Path != "hardware" {
		return errors.New("profile path must be software or hardware")
	}
	if p.Width < 2 || p.Height < 2 || p.Width%2 != 0 || p.Height%2 != 0 {
		return errors.New("profile dimensions must be positive even values")
	}
	if p.BitDepth != 8 && p.BitDepth != 10 && p.BitDepth != 12 {
		return errors.New("profile bit depth must be 8, 10 or 12")
	}
	if p.Preset == "" || len(p.Preset) > 32 {
		return errors.New("profile preset is required")
	}
	if p.Status != StatusCandidate && p.Status != StatusVerified && p.Status != StatusQualified && p.Status != StatusEnabled && p.Status != StatusUnsupported {
		return fmt.Errorf("invalid profile status %q", p.Status)
	}
	if p.Status != StatusCandidate && p.Status != StatusUnsupported {
		if !imageDigestPattern.MatchString(p.ImageIdentity) {
			return errors.New("verified profile requires an immutable image digest")
		}
		if !evidenceDigestPattern.MatchString(p.SmokeEvidenceSHA256) ||
			!evidenceDigestPattern.MatchString(p.SmokeTestID) {
			return errors.New("verified profile requires a smoke manifest digest and test ID")
		}
		if p.SmokeEvidenceCreatedAtUnix <= 0 ||
			p.SmokeEvidenceExpiresAtUnix <= p.SmokeEvidenceCreatedAtUnix {
			return errors.New("verified profile requires a valid smoke evidence lifetime")
		}
		if p.SmokeEvidenceExpiresAtUnix-p.SmokeEvidenceCreatedAtUnix > 3600 {
			return errors.New("smoke evidence lifetime must not exceed one hour")
		}
		if strings.TrimSpace(p.FFmpegVersion) == "" || strings.TrimSpace(p.EncoderVersion) == "" {
			return errors.New("verified profile requires exact FFmpeg and encoder versions")
		}
		if p.Packaging != "hls" && p.Packaging != "dash" && p.Packaging != "cmaf" {
			return errors.New("verified profile requires a supported packaging path")
		}
		pixelDepth := map[string]int{
			"yuv420p": 8, "yuv422p": 8, "yuv444p": 8,
			"yuv420p10le": 10, "yuv422p10le": 10, "yuv444p10le": 10,
			"yuv420p12le": 12, "yuv422p12le": 12, "yuv444p12le": 12,
		}
		if pixelDepth[p.PixelFormat] != p.BitDepth {
			return errors.New("verified profile pixel format does not match its bit depth")
		}
		chromaByPixel := map[string]string{
			"yuv420p": "4:2:0", "yuv420p10le": "4:2:0", "yuv420p12le": "4:2:0",
			"yuv422p": "4:2:2", "yuv422p10le": "4:2:2", "yuv422p12le": "4:2:2",
			"yuv444p": "4:4:4", "yuv444p10le": "4:4:4", "yuv444p12le": "4:4:4",
		}
		if chromaByPixel[p.PixelFormat] != p.Chroma {
			return errors.New("verified profile pixel format does not match its chroma format")
		}
	}
	if p.Status == StatusQualified || p.Status == StatusEnabled {
		if !evidenceDigestPattern.MatchString(p.CorpusEvidenceSHA256) {
			return errors.New("qualified profile requires representative corpus evidence")
		}
	}
	if (p.Status == StatusCandidate || p.Status == StatusUnsupported) && p.Enabled {
		return errors.New("candidate and unsupported profiles cannot be enabled")
	}
	expected := map[string]struct {
		codec       string
		path        string
		maxBitDepth int
	}{
		"av1_nvenc":  {codec: "av1", path: "hardware", maxBitDepth: 10},
		"libsvtav1":  {codec: "av1", path: "software", maxBitDepth: 10},
		"hevc_nvenc": {codec: "hevc", path: "hardware", maxBitDepth: 10},
		"libx265":    {codec: "hevc", path: "software", maxBitDepth: 12},
		"h264_nvenc": {codec: "h264", path: "hardware", maxBitDepth: 8},
		"libx264":    {codec: "h264", path: "software", maxBitDepth: 8},
	}
	expectedProfile, supportedEncoder := expected[p.Encoder]
	if !supportedEncoder || p.CodecFamily != expectedProfile.codec || p.Path != expectedProfile.path {
		return errors.New("encoder, codec family and execution path do not match the supported profile matrix")
	}
	if p.BitDepth > expectedProfile.maxBitDepth {
		return fmt.Errorf("encoder %q does not support a %d-bit profile", p.Encoder, p.BitDepth)
	}
	if p.Chroma != "4:2:0" && p.Chroma != "4:2:2" && p.Chroma != "4:4:4" {
		return errors.New("profile chroma format must be 4:2:0, 4:2:2 or 4:4:4")
	}
	if p.Status == StatusEnabled && !p.Enabled {
		return errors.New("enabled status requires the provider policy enabled flag")
	}
	if p.Path == "hardware" {
		if p.HardwareClass == "" {
			return errors.New("hardware profile requires a hardware class")
		}
		if p.Status != StatusCandidate && p.Status != StatusUnsupported &&
			(strings.TrimSpace(p.DeviceIdentity) == "" || strings.TrimSpace(p.DriverVersion) == "" || strings.TrimSpace(p.RuntimeVersion) == "") {
			return errors.New("verified hardware profile requires exact device, driver and runtime identity")
		}
	} else if p.HardwareClass != "" || p.DeviceIdentity != "" || p.DriverVersion != "" || p.RuntimeVersion != "" {
		return errors.New("software profile must not declare hardware identity")
	}
	return nil
}

type Request struct {
	UseCase        UseCase
	ExplicitCodec  string
	Production     bool
	ImageIdentity  string
	FFmpegVersion  string
	EncoderVersion string
	PixelFormat    string
	Packaging      string
	HardwareClass  string
	DeviceIdentity string
	DriverVersion  string
	RuntimeVersion string
	NowUnix        int64
	MinimumWidth   int
	MinimumHeight  int
	RequireTenBit  bool // Require at least 10-bit profile precision.
}

type Resolution struct {
	Profile        Profile
	RequestedCodec string
	SelectedCodec  string
	FallbackReason string
}

type Catalog struct {
	Profiles []Profile
}

func (c Catalog) Validate() error {
	if len(c.Profiles) == 0 || len(c.Profiles) > 128 {
		return errors.New("codec catalog must contain between 1 and 128 profiles")
	}
	seen := map[string]bool{}
	for _, profile := range c.Profiles {
		if err := profile.Validate(); err != nil {
			return fmt.Errorf("profile %q: %w", profile.ID, err)
		}
		if seen[profile.ID] {
			return fmt.Errorf("duplicate profile ID %q", profile.ID)
		}
		seen[profile.ID] = true
	}
	return nil
}

func (c Catalog) Resolve(request Request) (Resolution, error) {
	if err := c.Validate(); err != nil {
		return Resolution{}, err
	}
	order, err := encoderOrder(request.UseCase)
	if err != nil {
		return Resolution{}, err
	}
	profiles := SortedProfiles(c.Profiles)
	if request.NowUnix <= 0 {
		request.NowUnix = time.Now().Unix()
	}
	if !imageDigestPattern.MatchString(request.ImageIdentity) {
		return Resolution{}, errors.New("request must include the exact immutable worker image identity")
	}
	if request.MinimumWidth < 0 || request.MinimumHeight < 0 {
		return Resolution{}, errors.New("minimum dimensions must not be negative")
	}
	if request.ExplicitCodec != "" {
		matching := make([]Profile, 0, len(profiles))
		for _, profile := range profiles {
			if profile.CodecFamily == request.ExplicitCodec && eligible(profile, request) && matchesDimensions(profile, request) {
				matching = append(matching, profile)
			}
		}
		encoderRank := func(encoder string) int {
			for index, preferred := range order {
				if encoder == preferred {
					return index
				}
			}
			return len(order)
		}
		sort.SliceStable(matching, func(i, j int) bool {
			left, right := encoderRank(matching[i].Encoder), encoderRank(matching[j].Encoder)
			if left != right {
				return left < right
			}
			return matching[i].ID < matching[j].ID
		})
		if len(matching) > 0 {
			profile := matching[0]
			return Resolution{Profile: profile, RequestedCodec: request.ExplicitCodec, SelectedCodec: profile.CodecFamily}, nil
		}
		return Resolution{}, fmt.Errorf("explicit codec %q has no eligible verified profile", request.ExplicitCodec)
	}
	for index, encoder := range order {
		for _, profile := range profiles {
			if profile.Encoder != encoder || !eligible(profile, request) || !matchesDimensions(profile, request) {
				continue
			}
			reason := ""
			if index > 0 {
				reason = fmt.Sprintf("preferred encoder unavailable; selected verified fallback %s", encoder)
			}
			return Resolution{Profile: profile, RequestedCodec: "", SelectedCodec: profile.CodecFamily, FallbackReason: reason}, nil
		}
	}
	return Resolution{}, fmt.Errorf("no eligible encoder profile for use case %q", request.UseCase)
}

func eligible(profile Profile, request Request) bool {
	if !profile.Enabled || profile.Status == StatusCandidate || profile.Status == StatusUnsupported || profile.ImageIdentity != request.ImageIdentity {
		return false
	}
	if profile.Status != StatusCandidate && profile.Status != StatusUnsupported &&
		(profile.SmokeEvidenceCreatedAtUnix > request.NowUnix || profile.SmokeEvidenceExpiresAtUnix <= request.NowUnix) {
		return false
	}
	if request.FFmpegVersion != "" && profile.FFmpegVersion != request.FFmpegVersion ||
		request.EncoderVersion != "" && profile.EncoderVersion != request.EncoderVersion ||
		request.PixelFormat != "" && profile.PixelFormat != request.PixelFormat ||
		request.Packaging != "" && profile.Packaging != request.Packaging ||
		request.HardwareClass != "" && profile.HardwareClass != request.HardwareClass ||
		request.DeviceIdentity != "" && profile.DeviceIdentity != request.DeviceIdentity ||
		request.DriverVersion != "" && profile.DriverVersion != request.DriverVersion ||
		request.RuntimeVersion != "" && profile.RuntimeVersion != request.RuntimeVersion {
		return false
	}
	if request.Production {
		return profile.Status == StatusEnabled
	}
	return profile.Status == StatusVerified || profile.Status == StatusQualified || profile.Status == StatusEnabled
}

func matchesDimensions(profile Profile, request Request) bool {
	if profile.Width < request.MinimumWidth || profile.Height < request.MinimumHeight {
		return false
	}
	if request.RequireTenBit && profile.BitDepth < 10 {
		return false
	}
	if request.UseCase == UseCaseHDR4K && (profile.Width < 3840 || profile.Height < 2160 || profile.BitDepth < 10) {
		return false
	}
	return true
}

func encoderOrder(useCase UseCase) ([]string, error) {
	switch useCase {
	case UseCaseLive:
		return []string{"av1_nvenc", "hevc_nvenc", "h264_nvenc"}, nil
	case UseCaseVODQuality:
		return []string{"libsvtav1", "libx265", "libx264"}, nil
	case UseCaseLegacyDevice:
		return []string{"hevc_nvenc", "libx265", "h264_nvenc", "libx264"}, nil
	case UseCaseMaxCompatibility:
		return []string{"h264_nvenc", "libx264"}, nil
	case UseCaseHDR4K:
		return []string{"hevc_nvenc", "libx265", "av1_nvenc", "libsvtav1"}, nil
	default:
		return nil, fmt.Errorf("unknown codec use case %q", useCase)
	}
}

func SortedProfiles(profiles []Profile) []Profile {
	result := append([]Profile(nil), profiles...)
	sort.Slice(result, func(i, j int) bool { return result[i].ID < result[j].ID })
	return result
}
