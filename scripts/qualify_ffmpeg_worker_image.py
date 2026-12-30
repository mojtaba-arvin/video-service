#!/usr/bin/env python3
"""Qualify the isolated FFmpeg 7.1 candidate worker image with synthetic media."""

from __future__ import annotations

import argparse
import grp
import hashlib
import json
import os
import pwd
import re
import shutil
import subprocess
from pathlib import Path
from typing import Sequence


EXPECTED_CODEC_PACKAGES = {
    "ffmpeg7": "ffmpeg7-7.1.6-r0",
    "x264-libs": "x264-libs-0.164.3108-r1",
    "x265-libs": "x265-libs-4.2-r0",
    "libSvtAv1Enc": "libSvtAv1Enc-4.3.1-r0",
}
CANONICAL_420_FORMATS = (
    "yuv420p",
    "yuv420p10le",
    "yuv420p12le",
    "yuv420p16le",
)


def run(args: Sequence[str], *, timeout: int = 180) -> str:
    try:
        completed = subprocess.run(
            list(args),
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
        )
    except subprocess.CalledProcessError as exc:
        output = exc.stdout or exc.output or ""
        if isinstance(output, bytes):
            output = output.decode("utf-8", errors="replace")
        raise SystemExit(
            "command failed with exit code {}: {}\n{}".format(
                exc.returncode, " ".join(args), output
            )
        ) from exc
    except subprocess.TimeoutExpired as exc:
        output = exc.stdout or exc.output or ""
        if isinstance(output, bytes):
            output = output.decode("utf-8", errors="replace")
        raise SystemExit(
            "command timed out after {} seconds: {}\n{}".format(
                timeout, " ".join(args), output
            )
        ) from exc
    return completed.stdout


def require_package_versions(inventory: Sequence[str]) -> None:
    installed = {line.strip().split()[0] for line in inventory if line.strip()}
    for package, expected in EXPECTED_CODEC_PACKAGES.items():
        if expected not in installed:
            raise SystemExit(
                "unexpected package version for {}: {}; expected {}".format(
                    package, sorted(item for item in installed if item.startswith(package + "-")), expected
                )
            )


def require_encoder(inventory: str, encoder: str) -> None:
    if not any(
        re.search(r"\b" + re.escape(encoder) + r"\b", line)
        for line in inventory.splitlines()
    ):
        raise SystemExit("required encoder is missing: " + encoder)


def require_muxer(inventory: str, muxer: str) -> None:
    if not any(
        re.search(r"\b" + re.escape(muxer) + r"\b", line)
        for line in inventory.splitlines()
    ):
        raise SystemExit("required muxer is missing: " + muxer)


def pixel_format_bit_depth(pixel_format: str) -> int:
    if pixel_format.startswith("p010"):
        return 10
    if pixel_format.startswith("p012"):
        return 12
    if pixel_format.startswith("p016"):
        return 16
    match = re.search(r"p(9|10|12|14|16)(?:le|be)?$", pixel_format)
    return int(match.group(1)) if match else 8


def parse_encoder_capabilities(encoder: str, help_output: str) -> dict:
    match = re.search(r"Supported pixel formats:\s*([^\n]+)", help_output)
    if not match:
        raise ValueError("encoder does not report supported pixel formats: " + encoder)
    formats = match.group(1).split()
    if not formats:
        raise ValueError("encoder reports an empty pixel-format list: " + encoder)
    return {
        "pixel_formats": formats,
        "bit_depths": sorted({pixel_format_bit_depth(item) for item in formats}),
    }


def listed_pixel_formats(output: str) -> list[str]:
    formats = []
    for line in output.splitlines():
        match = re.match(r"^\s*[IOHPB.]{5}\s+([A-Za-z0-9_]+)\s+", line)
        if match:
            formats.append(match.group(1))
    return sorted(set(formats))


def probe_media(path: Path) -> dict[str, str]:
    output = run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=codec_name,pix_fmt",
            "-of",
            "json",
            str(path),
        ]
    )
    streams = json.loads(output).get("streams", [])
    if not streams:
        raise SystemExit("ffprobe found no video stream in " + str(path))
    return {
        "codec_name": streams[0].get("codec_name", ""),
        "pix_fmt": streams[0].get("pix_fmt", ""),
    }


def encoder_options(encoder: str) -> list[str]:
    if encoder == "libx264":
        return ["-preset", "ultrafast", "-crf", "30"]
    if encoder == "libx265":
        return [
            "-preset",
            "ultrafast",
            "-crf",
            "35",
            "-x265-params",
            "log-level=error",
        ]
    if encoder == "libsvtav1":
        return ["-preset", "12", "-crf", "50"]
    raise ValueError("unknown encoder: " + encoder)


def codec_tag(encoder: str) -> str:
    return {
        "libx264": "avc1",
        "libx265": "hvc1",
        "libsvtav1": "av01",
    }[encoder]


def encode(
    encoder: str,
    pixel_format: str,
    destination: Path,
) -> dict[str, str]:
    destination.parent.mkdir(parents=True, exist_ok=True)
    run(
        [
            "ffmpeg",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x180:rate=24",
            "-t",
            "1",
            "-an",
            "-threads",
            "1",
            "-c:v",
            encoder,
            *encoder_options(encoder),
            "-pix_fmt",
            pixel_format,
            "-tag:v",
            codec_tag(encoder),
            "-movflags",
            "+faststart",
            str(destination),
        ]
    )
    if not destination.is_file() or destination.stat().st_size == 0:
        raise SystemExit("encoder produced no output: " + encoder + " " + pixel_format)
    result = probe_media(destination)
    expected_codec = {
        "libx264": "h264",
        "libx265": "hevc",
        "libsvtav1": "av1",
    }[encoder]
    if result["codec_name"] != expected_codec or result["pix_fmt"] != pixel_format:
        raise SystemExit(
            "unexpected ffprobe result for {} {}: {}".format(
                encoder, pixel_format, result
            )
        )
    return result


def package_variant(
    name: str,
    encoder: str,
    pixel_format: str,
    media_root: Path,
    *,
    fragmented_mp4: bool,
) -> dict:
    extension = "m4s" if fragmented_mp4 else "ts"
    hls_dir = media_root / (name + "-hls")
    hls_dir.mkdir(parents=True)
    playlist = hls_dir / "index.m3u8"
    segment_pattern = hls_dir / ("segment%03d." + extension)
    hls_args = [
        "ffmpeg",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=320x180:rate=24",
        "-t",
        "2",
        "-an",
        "-threads",
        "1",
        "-c:v",
        encoder,
        *encoder_options(encoder),
        "-pix_fmt",
        pixel_format,
        "-g",
        "24",
        "-f",
        "hls",
        "-hls_time",
        "1",
        "-hls_list_size",
        "0",
        "-hls_playlist_type",
        "vod",
        "-hls_segment_filename",
        str(segment_pattern),
    ]
    if fragmented_mp4:
        hls_args.extend(["-tag:v", codec_tag(encoder)])
        hls_args.extend(
            ["-hls_segment_type", "fmp4", "-hls_fmp4_init_filename", "init.mp4"]
        )
    hls_args.append(str(playlist))
    run(hls_args)
    hls_segments = sorted(hls_dir.glob("*.m4s" if fragmented_mp4 else "*.ts"))
    if not playlist.is_file() or not hls_segments:
        raise SystemExit(name + " HLS packaging produced no manifest or segments")
    if fragmented_mp4 and not (hls_dir / "init.mp4").is_file():
        raise SystemExit(name + " HLS fMP4 packaging produced no initialization segment")
    hls_readback = probe_media(playlist)

    dash_dir = media_root / (name + "-dash")
    dash_dir.mkdir(parents=True)
    dash_manifest = dash_dir / "manifest.mpd"
    run(
        [
            "ffmpeg",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x180:rate=24",
            "-t",
            "2",
            "-an",
            "-threads",
            "1",
            "-c:v",
            encoder,
            *encoder_options(encoder),
            "-pix_fmt",
            pixel_format,
            "-tag:v",
            codec_tag(encoder),
            "-g",
            "24",
            "-f",
            "dash",
            "-seg_duration",
            "1",
            "-use_template",
            "1",
            "-use_timeline",
            "1",
            "-init_seg_name",
            "init-$RepresentationID$.m4s",
            "-media_seg_name",
            "chunk-$RepresentationID$-$Number%05d$.m4s",
            "-adaptation_sets",
            "id=0,streams=v",
            str(dash_manifest),
        ]
    )
    dash_segments = sorted(dash_dir.glob("*.m4s"))
    if not dash_manifest.is_file() or not dash_segments:
        raise SystemExit(name + " DASH packaging produced no manifest or segments")
    dash_readback = probe_media(dash_manifest)
    expected_codec = {
        "libx264": "h264",
        "libx265": "hevc",
        "libsvtav1": "av1",
    }[encoder]
    for label, result in (("HLS", hls_readback), ("DASH", dash_readback)):
        if result["codec_name"] != expected_codec or result["pix_fmt"] != pixel_format:
            raise SystemExit(
                "{} {} package read-back mismatch: {}".format(name, label, result)
            )
    return {
        "status": "passed",
        "codec": expected_codec,
        "pixel_format": pixel_format,
        "hls": {
            "status": "passed",
            "manifest": playlist.relative_to(media_root.parent).as_posix(),
            "segments": len(hls_segments),
            "readback": hls_readback,
        },
        "dash": {
            "status": "passed",
            "manifest": dash_manifest.relative_to(media_root.parent).as_posix(),
            "segments": len(dash_segments),
            "readback": dash_readback,
        },
    }


def media_inventory(media_root: Path, evidence_root: Path) -> list[dict]:
    artifacts = []
    for path in sorted(media_root.rglob("*")):
        if not path.is_file():
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        artifacts.append(
            {
                "path": path.relative_to(evidence_root).as_posix(),
                "sha256": "sha256:" + digest,
                "size_bytes": path.stat().st_size,
            }
        )
    return artifacts



def require_runtime_identity() -> dict:
    effective_uid = os.geteuid()
    effective_gid = os.getegid()
    if effective_uid == 0:
        raise SystemExit("FFmpeg worker qualification must run as a non-root user")
    try:
        user = pwd.getpwuid(effective_uid)
        group = grp.getgrgid(effective_gid)
    except KeyError as exc:
        raise SystemExit("FFmpeg worker runtime identity is not present in the image") from exc
    if user.pw_name != "ffmpeg" or user.pw_uid != 10001:
        raise SystemExit(
            "unexpected FFmpeg worker user: {} (uid {}); expected ffmpeg (uid 10001)".format(
                user.pw_name, user.pw_uid
            )
        )
    if group.gr_name != "video":
        raise SystemExit(
            "unexpected FFmpeg worker group: {}; expected video".format(group.gr_name)
        )
    return {
        "user": user.pw_name,
        "uid": user.pw_uid,
        "group": group.gr_name,
        "gid": effective_gid,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--expected-ffmpeg-version", default="7.1.6")
    parser.add_argument("--expected-package-version", default="7.1.6-r0")
    parser.add_argument("--base-image", required=True)
    parser.add_argument("--source-revision", default="unknown")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    runtime_identity = require_runtime_identity()

    package_inventory = run(["apk", "info", "-v"]).splitlines()
    require_package_versions(package_inventory)

    version_output = run(["ffmpeg", "-hide_banner", "-version"])
    version_line = version_output.splitlines()[0]
    if not re.search(
        r"^ffmpeg version " + re.escape(args.expected_ffmpeg_version) + r"(?:\s|$)",
        version_line,
    ):
        raise SystemExit(
            "unexpected FFmpeg version: {}; expected {}".format(
                version_line, args.expected_ffmpeg_version
            )
        )
    if EXPECTED_CODEC_PACKAGES["ffmpeg7"] != "ffmpeg7-" + args.expected_package_version:
        raise SystemExit("expected FFmpeg package version does not match the pinned package lock")

    encoders_output = run(["ffmpeg", "-hide_banner", "-encoders"])
    buildconf_output = run(["ffmpeg", "-hide_banner", "-buildconf"])
    encoder_capabilities = {}
    for encoder, flag in (
        ("libsvtav1", "--enable-libsvtav1"),
        ("libx264", "--enable-libx264"),
        ("libx265", "--enable-libx265"),
    ):
        require_encoder(encoders_output, encoder)
        if flag not in buildconf_output:
            raise SystemExit("FFmpeg build configuration is missing " + flag)
        help_output = run(["ffmpeg", "-hide_banner", "-h", "encoder=" + encoder])
        encoder_capabilities[encoder] = parse_encoder_capabilities(
            encoder, help_output
        )
        if "yuv420p" not in encoder_capabilities[encoder]["pixel_formats"]:
            raise SystemExit(encoder + " does not advertise the required 8-bit yuv420p format")

    muxers_output = run(["ffmpeg", "-hide_banner", "-muxers"])
    for muxer in ("mp4", "hls", "dash"):
        require_muxer(muxers_output, muxer)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    media_root = args.output.parent / "media"
    if media_root.exists():
        shutil.rmtree(media_root)
    media_root.mkdir(parents=True)

    encode_results = {}
    canonical = {
        "libx264": "h264",
        "libx265": "hevc",
        "libsvtav1": "av1",
    }
    for encoder, name in canonical.items():
        formats = encoder_capabilities[encoder]["pixel_formats"]
        test_formats = [fmt for fmt in CANONICAL_420_FORMATS if fmt in formats]
        if "yuv420p" not in test_formats:
            raise SystemExit(encoder + " does not expose a testable 8-bit 4:2:0 format")
        for pixel_format in test_formats:
            depth = pixel_format_bit_depth(pixel_format)
            output_path = media_root / "{}-{}bit.mp4".format(name, depth)
            encode_results["{}_{}bit".format(name, depth)] = {
                "status": "passed",
                "pixel_format": pixel_format,
                "bit_depth": depth,
                "readback": encode(encoder, pixel_format, output_path),
            }

    packaging = {}
    for name, encoder, fragmented_mp4 in (
        ("h264", "libx264", False),
        ("hevc", "libx265", True),
        ("av1", "libsvtav1", True),
    ):
        packaging[name] = package_variant(
            name,
            encoder,
            "yuv420p",
            media_root,
            fragmented_mp4=fragmented_mp4,
        )

    pixel_formats_output = run(["ffmpeg", "-hide_banner", "-pix_fmts"])
    all_pixel_formats = listed_pixel_formats(pixel_formats_output)
    hardware_encoders = sorted(
        {
            token
            for line in encoders_output.splitlines()
            for token in line.split()
            if token.endswith(("_nvenc", "_qsv", "_vaapi", "_amf", "_v4l2m2m"))
        }
    )
    media_artifacts = media_inventory(media_root, args.output.parent)
    manifest = {
        "schema_version": 1,
        "base_image": args.base_image,
        "source_revision": args.source_revision,
        "runtime_identity": runtime_identity,
        "alpine_release": Path("/etc/alpine-release").read_text(encoding="utf-8").strip(),
        "ffmpeg": {
            "version": args.expected_ffmpeg_version,
            "package": EXPECTED_CODEC_PACKAGES["ffmpeg7"],
            "version_output": version_line,
            "build_flags": [
                flag
                for flag in (
                    "--enable-libsvtav1",
                    "--enable-libx264",
                    "--enable-libx265",
                )
                if flag in buildconf_output
            ],
        },
        "codec_packages": EXPECTED_CODEC_PACKAGES,
        "package_inventory": sorted(package_inventory),
        "encoders": ["libsvtav1", "libx264", "libx265"],
        "encoder_capabilities": encoder_capabilities,
        "pixel_formats": all_pixel_formats,
        "muxers": ["mp4", "hls", "dash"],
        "smoke_tests": {
            "synthetic_encodes_and_ffprobe_readback": encode_results,
            "codec_packaging_and_manifest_readback": packaging,
        },
        "media_artifacts": media_artifacts,
        "hardware_qualification": {
            "status": "not_qualified",
            "reason": "CI has no qualified GPU device; advertised encoder names are not device or throughput evidence.",
            "advertised_hardware_encoders": hardware_encoders,
        },
    }
    args.output.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    # CI host steps append image metadata after this non-root container exits.
    args.output.chmod(0o666)


if __name__ == "__main__":
    main()
