"""Private, disposable Jellyfin API/HLS validation; run in its validation Pod."""
import concurrent.futures
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

BASE = 'http://127.0.0.1:8096'
STATE = Path('/run/rffmpeg/jellyfin-validation-session.json')
TOKEN = ''
DEVICE = 'eva-validation'


def request(path, data=None, method=None, device=DEVICE, raw=False):
    auth = f'MediaBrowser Client="Eva validation", Device="Private validation", DeviceId="{device}", Version="1.0"'
    if TOKEN:
        auth += f', Token="{TOKEN}"'
    req = urllib.request.Request(BASE + path, None if data is None else json.dumps(data).encode(),
                                 {'Authorization': auth, 'Content-Type': 'application/json'}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            body = r.read()
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f'{req.get_method()} {path.split("?")[0]}: HTTP {exc.code}: {exc.read()[:400]!r}') from None
    return body if raw else (json.loads(body) if body else None)


def setup():
    global TOKEN
    if STATE.exists():
        state = json.loads(STATE.read_text())
        TOKEN = state['AccessToken']
        return state
    password = secrets.token_urlsafe(24)
    request('/Startup/Configuration', {'UICulture': 'en-US', 'MetadataCountryCode': 'US', 'PreferredMetadataLanguage': 'en'})
    request('/Startup/User')
    request('/Startup/User', {'Name': 'eva-validation', 'Password': password})
    request('/Startup/RemoteAccess', {'EnableRemoteAccess': False, 'EnableAutomaticPortMapping': False})
    request('/Startup/Complete', method='POST')
    state = request('/Users/AuthenticateByName', {'Username': 'eva-validation', 'Pw': password})
    TOKEN = state['AccessToken']
    STATE.write_text(json.dumps(state))
    STATE.chmod(0o600)
    encoding = request('/System/Configuration/encoding')
    encoding.update(HardwareAccelerationType='vaapi', VaapiDevice='/dev/dri/renderD128',
                    EncoderAppPathDisplay='/opt/eva/bin/ffmpeg', EnableHardwareEncoding=True,
                    EnableTonemapping=True, EnableVppTonemapping=False, TonemappingAlgorithm='bt2390',
                    TranscodingTempPath='/cache/transcodes', EnableThrottling=True, ThrottleDelaySeconds=120,
                    AllowHevcEncoding=False, AllowAv1Encoding=False)
    request('/System/Configuration/encoding', encoding)
    library_options = {
        'EnableRealtimeMonitor': False, 'EnableInternetProviders': False,
        'PathInfos': [{'Path': '/test-media'}],
        'TypeOptions': [{'Type': 'Movie', 'MetadataFetchers': [], 'ImageFetchers': []}],
    }
    request('/Library/VirtualFolders?name=EvaValidation&collectionType=movies&refreshLibrary=true',
            {'LibraryOptions': library_options})
    return state


def main():
    state = setup()
    user = state['User']['Id']
    for _ in range(60):
        items = request('/Items?' + urllib.parse.urlencode({'UserId': user, 'Recursive': 'true',
                         'IncludeItemTypes': 'Movie,Video', 'Fields': 'MediaSources,MediaStreams,Path'}))
        filename = Path(os.environ.get('EVA_VALIDATION_SOURCE', '/test-media/eva-capacity-hdr.mkv')).name
        candidates = [i for i in items['Items'] if i.get('Path', '').endswith(filename)]
        if candidates and any(s.get('Type') == 'Video' and s.get('Width')
                              for s in candidates[0].get('MediaStreams', [])):
            break
        time.sleep(2)
    else:
        raise RuntimeError('The disposable fixture was not indexed')
    item = candidates[0]
    video = next(s for s in item['MediaStreams'] if s['Type'] == 'Video')
    assert video.get('VideoRange') == 'HDR', video
    capture = Path('/cache/validation-native') / uuid.uuid4().hex[:12]
    capture.mkdir(parents=True)
    profile = {
        'Name': 'Eva H264 1080p validation', 'MaxStreamingBitrate': 12500000,
        'DirectPlayProfiles': [],
        'TranscodingProfiles': [{'Container': 'ts', 'Type': 'Video', 'VideoCodec': 'h264',
                                'AudioCodec': 'aac', 'Protocol': 'hls', 'Context': 'Streaming',
                                'MaxAudioChannels': '2', 'BreakOnNonKeyFrames': False}],
        'CodecProfiles': [{'Type': 'Video', 'Codec': 'h264', 'Conditions': [
            {'Condition': 'LessThanEqual', 'Property': 'Width', 'Value': '1920', 'IsRequired': True},
            {'Condition': 'LessThanEqual', 'Property': 'Height', 'Value': '1080', 'IsRequired': True}]}],
    }

    def play(i, start_ticks=None, subtitle=None):
        device = f'eva-validation-{uuid.uuid4().hex[:10]}'
        body = {
            'UserId': user, 'DeviceProfile': profile, 'MaxStreamingBitrate': 12000000 + i * 10000,
            'EnableDirectPlay': False, 'EnableDirectStream': False, 'EnableTranscoding': True,
            'AllowVideoStreamCopy': False, 'AllowAudioStreamCopy': False,
            'SubtitleStreamIndex': -1,
            'IsPlayback': True, 'StartTimeTicks': i * 1000000 if start_ticks is None else start_ticks,
        }
        if subtitle is not None:
            body['SubtitleStreamIndex'] = subtitle
        info = request(f'/Items/{item["Id"]}/PlaybackInfo', body, device=device)
        source = info['MediaSources'][0]
        url = source.get('TranscodingUrl')
        if not url:
            raise RuntimeError('Jellyfin did not offer HLS transcoding')
        parsed = urllib.parse.urlsplit(url)
        query = urllib.parse.parse_qs(parsed.query)
        query.update(MaxWidth=['1920'], MaxHeight=['1080'], VideoBitrate=[str(11500000+i*10000)],
                     DeviceId=[device], AllowVideoStreamCopy=['false'], SubtitleStreamIndex=['-1'])
        if subtitle is not None:
            query.update(SubtitleStreamIndex=[str(subtitle)], SubtitleMethod=['Encode'])
        url = parsed.path + '?' + urllib.parse.urlencode(query, doseq=True)
        started = time.monotonic()
        try:
            playlist = request(url, device=device, raw=True).decode()
            uris = [s for s in playlist.splitlines() if s and not s.startswith('#')]
            assert uris, playlist
            variant = urllib.parse.urljoin(url, uris[0])
            media = request(variant, device=device, raw=True).decode()
            segments = [s for s in media.splitlines() if s and not s.startswith('#')]
            assert segments, media
            durations = [float(s.split(':', 1)[1].rstrip(',')) for s in media.splitlines() if s.startswith('#EXTINF:')]
            first = 0
            if start_ticks:
                position = 0
                while first < len(segments) - 3 and position < start_ticks / 10000000:
                    position += durations[first]
                    first += 1
            payloads = [request(urllib.parse.urljoin(variant, s), device=device, raw=True)
                        for s in segments[first:first+3]]
            sizes = [len(b) for b in payloads]
            assert all(s > 1000 for s in sizes)
            segment = capture / f'{i}.ts'
            segment.write_bytes(payloads[0])
            probe = json.loads(subprocess.check_output(['/opt/eva/bin/ffprobe', '-v', 'error',
                                '-show_streams', '-of', 'json', '-i', str(segment)], timeout=30))
            output_video = next(s for s in probe['streams'] if s['codec_type'] == 'video')
            assert output_video['codec_name'] == 'h264'
            assert output_video['width'] <= 1920 and output_video['height'] <= 1080, output_video
            # Hold overlapping clients long enough to inspect actual remote jobs.
            time.sleep(max(0, 20 - (time.monotonic() - started)))
            return {'index': i, 'first_segments_bytes': sizes, 'seconds': time.monotonic() - started,
                    'first_segment_index': first,
                    'video': {k: output_video.get(k) for k in ('codec_name', 'width', 'height', 'color_space', 'color_transfer')}}
        finally:
            request('/Videos/ActiveEncodings?' + urllib.parse.urlencode({
                'deviceId': device, 'playSessionId': info['PlaySessionId']}), method='DELETE', device=device)

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(play, i) for i in range(4)]
        time.sleep(8)
        with sqlite3.connect('/run/rffmpeg/rffmpeg.db') as db:
            active = db.execute('SELECT h.hostname, COUNT(*) FROM processes p JOIN hosts h ON h.id=p.host_id '
                                'WHERE p.cmd LIKE "ffmpeg % -i %" GROUP BY h.hostname').fetchall()
        results = [f.result() for f in futures]
    seek = play(4, 200000000)
    subtitle = next((s['Index'] for s in item['MediaStreams']
                     if s['Type'] == 'Subtitle' and s.get('IsExternal')), None)
    assert subtitle is not None, 'The external subtitle fixture was not indexed'
    burned = play(5, subtitle=subtitle)
    result = {'server_version': request('/System/Info/Public')['Version'], 'clients': results,
              'active': active, 'seek_to_twenty_seconds': seek, 'subtitle_burn_in': burned,
              'captured_segments': str(capture)}
    Path('/run/rffmpeg/jellyfin-validation-result.json').write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
