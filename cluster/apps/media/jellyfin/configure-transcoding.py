"""Prepare Eva acceleration and shared FFmpeg paths while the server is stopped."""
import os
from pathlib import Path
import shutil
import subprocess
import xml.etree.ElementTree as ET


def main(config_root=Path('/config'), cache_root=Path('/cache')):
    config = config_root / 'encoding.xml'
    if not config.is_file():
        raise RuntimeError('Expected the existing Jellyfin configuration')
    backup = config.with_name('encoding.xml.pre-eva')
    if not backup.exists():
        shutil.copy2(config, backup)
    shared = cache_root / 'shared'
    shared.mkdir(parents=True, exist_ok=True)
    trees = {
        'cache': config_root / 'cache',
        'metadata': config_root / 'data/metadata',
        'subtitles': config_root / 'data/data/subtitles',
        'attachments': config_root / 'data/data/attachments',
        'trickplay': config_root / 'data/data/trickplay',
    }
    imported = shared / '.jellyfin-state-imported'
    for name in ['transcodes', 'tmp', 'shaders']:
        directory = cache_root / name
        directory.mkdir(exist_ok=True)
        os.chown(directory, 1000, 1000)
    if not imported.exists():
        for name, source in trees.items():
            destination = shared / name
            destination.mkdir(exist_ok=True)
            if Path(source).is_dir():
                subprocess.run(['cp', '-a', str(source) + '/.', str(destination) + '/'], check=True)
            os.chown(destination, 1000, 1000)
            print('Preserved existing shared tree:', name, flush=True)
        imported.touch()
    tree = ET.parse(config)
    root = tree.getroot()
    if root.tag != 'EncodingOptions':
        raise RuntimeError('Unexpected Jellyfin encoding configuration root')
    values = dict(HardwareAccelerationType='vaapi', VaapiDevice='/dev/dri/renderD128',
                  EncoderAppPathDisplay='/opt/eva/bin/ffmpeg', EnableHardwareEncoding='true',
                  EnableTonemapping='true', EnableVppTonemapping='false', EncodingThreadCount='2',
                  TranscodingTempPath='/cache/transcodes', EncoderPreset='auto',
                  EnableThrottling='true', ThrottleDelaySeconds='120')
    for name, value in values.items():
        node = root.find(name)
        if node is None:
            node = ET.SubElement(root, name)
        node.text = value
    codecs = root.find('HardwareDecodingCodecs')
    if codecs is None:
        codecs = ET.SubElement(root, 'HardwareDecodingCodecs')
    codecs.clear()
    for codec in ['h264', 'hevc', 'vp9', 'av1']:
        ET.SubElement(codecs, 'string').text = codec
    temporary = config.with_name('encoding.xml.eva-pending')
    tree.write(temporary, encoding='utf-8', xml_declaration=True)
    os.chown(temporary, 1000, 1000)
    temporary.chmod(0o644)
    temporary.replace(config)
    print('Configured Eva VAAPI and shared FFmpeg storage; retained original RBD trees.', flush=True)


if __name__ == '__main__':
    main()
