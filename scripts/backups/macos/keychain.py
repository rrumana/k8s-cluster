"""Store backup credentials through the native macOS Keychain API, never argv."""
import ctypes as C
import json
import uuid

CF = C.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')
SEC = C.CDLL('/System/Library/Frameworks/Security.framework/Security')
P = C.c_void_p
CF.CFStringCreateWithCString.argtypes = [P, C.c_char_p, C.c_uint32]
CF.CFStringCreateWithCString.restype = P
CF.CFDataCreate.argtypes = [P, P, C.c_long]
CF.CFDataCreate.restype = P
CF.CFDictionaryCreate.argtypes = [P, C.POINTER(P), C.POINTER(P), C.c_long, P, P]
CF.CFDictionaryCreate.restype = P
CF.CFDataGetLength.argtypes = [P]
CF.CFDataGetLength.restype = C.c_long
CF.CFDataGetBytePtr.argtypes = [P]
CF.CFDataGetBytePtr.restype = P
CF.CFRelease.argtypes = [P]
SEC.SecItemCopyMatching.argtypes = [P, C.POINTER(P)]
SEC.SecItemCopyMatching.restype = C.c_int32
SEC.SecItemAdd.argtypes = [P, C.POINTER(P)]
SEC.SecItemAdd.restype = C.c_int32
SEC.SecItemDelete.argtypes = [P]
SEC.SecItemDelete.restype = C.c_int32

SERVICE = 'household-backups:iphone-kaylee'
ACCOUNT = 'iphone-kaylee'

def constant(name, library=SEC):
    return P.in_dll(library, name).value

def dictionary(service, extra=None):
    owned = []
    def string(value):
        obj = CF.CFStringCreateWithCString(None, value.encode(), 0x08000100)
        owned.append(obj)
        return obj
    pairs = [(constant('kSecClass'), constant('kSecClassGenericPassword')),
             (constant('kSecAttrService'), string(service)),
             (constant('kSecAttrAccount'), string(ACCOUNT))]
    for name, value in (extra or {}).items():
        if isinstance(value, bytes):
            buffer = C.create_string_buffer(value)
            obj = CF.CFDataCreate(None, buffer, len(value))
            owned.append(obj)
        elif isinstance(value, str):
            obj = string(value)
        else:
            obj = value
        pairs.append((constant(name), obj))
    keys = (P * len(pairs))(*(key for key, value in pairs))
    values = (P * len(pairs))(*(value for key, value in pairs))
    key_callbacks = C.addressof(C.c_byte.in_dll(CF, 'kCFTypeDictionaryKeyCallBacks'))
    value_callbacks = C.addressof(C.c_byte.in_dll(CF, 'kCFTypeDictionaryValueCallBacks'))
    result = CF.CFDictionaryCreate(None, keys, values, len(pairs), key_callbacks, value_callbacks)
    for obj in owned:
        CF.CFRelease(obj)
    return result

def get(service=SERVICE):
    query = dictionary(service, {'kSecReturnData': constant('kCFBooleanTrue', CF),
                                 'kSecMatchLimit': constant('kSecMatchLimitOne')})
    result = P()
    try:
        status = SEC.SecItemCopyMatching(query, C.byref(result))
        if status == -25300:
            return None
        if status != 0:
            raise RuntimeError(f'Keychain read failed (OSStatus {status})')
        return json.loads(C.string_at(CF.CFDataGetBytePtr(result), CF.CFDataGetLength(result)))
    finally:
        if result.value:
            CF.CFRelease(result)
        CF.CFRelease(query)

def put(value, service=SERVICE):
    existing = get(service)
    if existing is not None:
        if existing == value:
            return
        raise RuntimeError('Existing Keychain record differs; refusing to replace established credentials')
    query = dictionary(service, {'kSecValueData': json.dumps(value).encode(),
                                 'kSecAttrLabel': 'Ceph household backup: Kaylee iPhone'})
    try:
        status = SEC.SecItemAdd(query, None)
        if status != 0:
            raise RuntimeError(f'Keychain write failed (OSStatus {status})')
    finally:
        CF.CFRelease(query)
    if get(service) != value:
        raise RuntimeError('Keychain read-back comparison failed')

def delete(service):
    query = dictionary(service)
    try:
        status = SEC.SecItemDelete(query)
        if status not in (0, -25300):
            raise RuntimeError(f'Keychain delete failed (OSStatus {status})')
    finally:
        CF.CFRelease(query)

if __name__ == '__main__':
    import sys
    if sys.argv[1:] == ['self-test']:
        service = SERVICE + ':test:' + uuid.uuid4().hex
        try:
            value = {'non_secret_probe': uuid.uuid4().hex}
            put(value, service)
            assert get(service) == value
        finally:
            delete(service)
        print('Native Keychain round-trip passed; test item removed.')
    elif sys.argv[1:] == ['status']:
        value = get()
        print(json.dumps({'configured': value is not None, 'service': SERVICE,
                          'repository': value.get('repository') if value else None}))
    else:
        raise SystemExit('Use self-test or status; secret values are never printed.')
