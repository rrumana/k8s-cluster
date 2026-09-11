#!/bin/sh
set -eu
config=/config/encoding.xml
mkdir -p /cache/transcodes
chown 1000:1000 /cache/transcodes
# Preserve all unrelated settings and a recoverable pre-migration copy.
test -s "$config"
if [ ! -e /config/encoding.xml.pre-spark ]; then
  cp -p "$config" /config/encoding.xml.pre-spark
fi
xmlstarlet ed -L \
  -u /EncodingOptions/HardwareAccelerationType -v nvenc \
  -u /EncodingOptions/EnableHardwareEncoding -v true \
  -u /EncodingOptions/EnableEnhancedNvdecDecoder -v true \
  -u /EncodingOptions/TranscodingTempPath -v /cache/transcodes \
  -u /EncodingOptions/EncoderPreset -v auto \
  -u /EncodingOptions/EnableThrottling -v true \
  -u /EncodingOptions/ThrottleDelaySeconds -v 120 \
  "$config"
chown 1000:1000 "$config"
test "$(xmlstarlet sel -t -v /EncodingOptions/HardwareAccelerationType "$config")" = nvenc
echo 'Configured NVIDIA NVENC and disk-backed transcode cache.'
