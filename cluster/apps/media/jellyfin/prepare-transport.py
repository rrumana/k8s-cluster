import os
from pathlib import Path
import subprocess
import xml.etree.ElementTree as ET

state = Path('/run/rffmpeg')
state.mkdir(exist_ok=True)
for directory in ['/config/data/data', '/config/data/metadata', '/config/cache', '/config/log']:
    Path(directory).mkdir(parents=True, exist_ok=True)
if os.environ.get('EVA_VALIDATION') == 'true':
    Path('/cache/transcodes').mkdir(parents=True, exist_ok=True)
    Path('/cache/transcodes/.jellyfin-transcode').touch()
    root = ET.Element('EncodingOptions')
    values = dict(HardwareAccelerationType='vaapi', VaapiDevice='/dev/dri/renderD128',
                  EncoderAppPathDisplay='/opt/eva/bin/ffmpeg', EnableHardwareEncoding='true',
                  EnableTonemapping='true', EnableVppTonemapping='false', TonemappingAlgorithm='bt2390',
                  EncodingThreadCount='2', TranscodingTempPath='/cache/transcodes',
                  EnableThrottling='true', ThrottleDelaySeconds='120',
                  EnableDecodingColorDepth10Hevc='true', EnableDecodingColorDepth10Vp9='true',
                  AllowHevcEncoding='false', AllowAv1Encoding='false')
    for key, value in values.items():
        ET.SubElement(root, key).text = value
    codecs = ET.SubElement(root, 'HardwareDecodingCodecs')
    for codec in ['h264', 'hevc', 'vp9', 'av1', 'mpeg2video']:
        ET.SubElement(codecs, 'string').text = codec
    ET.ElementTree(root).write('/config/encoding.xml', encoding='utf-8', xml_declaration=True)
key = state / 'id_ed25519'
key.write_bytes(Path('/credentials/client/privateKey').read_bytes())
key.chmod(0o600)
host_key = Path('/credentials/host/publicKey').read_text().strip()
hosts = [f'jellyfin-ffmpeg-{i}.jellyfin-ffmpeg.media.svc.cluster.local' for i in range(4)]
(state / 'known_hosts').write_text(''.join(f'[{host}]:2222 {host_key}\n' for host in hosts))
subprocess.run(['/opt/eva/bin/rffmpeg', 'init', '--no-root', '--yes'], check=True)
for host in hosts:
    subprocess.run(['/opt/eva/bin/rffmpeg', 'add', host], check=True)
