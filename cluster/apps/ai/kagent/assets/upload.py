"""Mirror the exact enabled sandbox archives to the dedicated snapshot bucket."""
import datetime
import hashlib
import hmac
import json
import os
import urllib.error
import urllib.parse
import urllib.request

ENDPOINT = os.environ['S3_ENDPOINT'].rstrip('/')
BUCKET = os.environ['BUCKET_NAME']
REGION = 'us-east-1'
KEY = os.environ['AWS_ACCESS_KEY_ID']
SECRET = os.environ['AWS_SECRET_ACCESS_KEY']
ASSETS = [
    ('v6', 'amd64', '20261026.0', 'x86_64', '708afc62f2ee82d19930c703e85f9dab4f27a78c0aec40c0f55eb1040107f1a7'),
    ('v7', 'amd64', '20261102.0', 'x86_64', 'a1439ffbba7d212e0fde32ea79fa9bb51cbc4c5f6c16af1f047260290b861d42'),
    ('v6', 'arm64', '20261026.0', 'aarch64', '6257e49955f13e6caceb2c4181c5dc5406c460e805940c944e67ad65553f5b02'),
    ('v7', 'arm64', '20261102.0', 'aarch64', 'f702ae92ad7a0c4134be34ca23f52966dbb696db0c0f5b8ec439210ab2cd7c6a'),
]


def signed(method, object_name, data=b'', checksum=None):
    now = datetime.datetime.now(datetime.timezone.utc)
    date, amzdate = now.strftime('%Y%m%d'), now.strftime('%Y%m%dT%H%M%SZ')
    host = urllib.parse.urlparse(ENDPOINT).netloc
    path = '/' + BUCKET + '/' + object_name
    payload = hashlib.sha256(data).hexdigest()
    headers = {'host': host, 'x-amz-content-sha256': payload, 'x-amz-date': amzdate}
    if checksum:
        headers['x-amz-meta-sha256'] = checksum
    signed_headers = ';'.join(sorted(headers))
    canonical = ''.join(key + ':' + headers[key] + '\n' for key in sorted(headers))
    request = '\n'.join([method, path, '', canonical, signed_headers, payload])
    scope = date + '/' + REGION + '/s3/aws4_request'
    message = '\n'.join(['AWS4-HMAC-SHA256', amzdate, scope, hashlib.sha256(request.encode()).hexdigest()])
    def sign(key, value):
        return hmac.new(key, value.encode(), hashlib.sha256).digest()
    key = sign(sign(sign(sign(('AWS4' + SECRET).encode(), date), REGION), 's3'), 'aws4_request')
    signature = hmac.new(key, message.encode(), hashlib.sha256).hexdigest()
    headers['Authorization'] = 'AWS4-HMAC-SHA256 Credential=' + KEY + '/' + scope + ', SignedHeaders=' + signed_headers + ', Signature=' + signature
    return urllib.request.urlopen(urllib.request.Request(ENDPOINT + path,
        data=data if method == 'PUT' else None, headers=headers, method=method), timeout=90)


for version, arch, release, platform, checksum in ASSETS:
    object_name = 'runtime/gvisor-' + version + '-' + arch + '.tar.zstd'
    try:
        with signed('HEAD', object_name) as response:
            if response.headers.get('x-amz-meta-sha256') != checksum:
                raise RuntimeError('Refusing to replace an existing object with a different checksum')
            print('Verified existing ' + object_name, flush=True)
            continue
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise RuntimeError('Object-store lookup failed: ' + str(error.code)) from None
    source = 'https://storage.googleapis.com/gvisor/releases/release/' + release + '/' + platform + '/gvisor.tar.zstd'
    with urllib.request.urlopen(source, timeout=90) as response:
        data = response.read(80 * 1024 * 1024)
        if response.read(1):
            raise RuntimeError('Sandbox asset exceeds the expected maximum size')
    if hashlib.sha256(data).hexdigest() != checksum:
        raise RuntimeError('Sandbox asset checksum mismatch')
    with signed('PUT', object_name, data=data, checksum=checksum) as response:
        if response.status != 200:
            raise RuntimeError('Object-store upload did not succeed')
    print(json.dumps({'object': object_name, 'sha256': checksum, 'bytes': len(data)}), flush=True)
print('All four sandbox assets verified in the dedicated bucket')
