"""Headless Mesa GLES compute shader. Probe mode compiles without dispatching."""

import ctypes as c
import glob
import os
import sys

os.environ["__EGL_VENDOR_LIBRARY_FILENAMES"] = (
    "/run/opengl-driver/share/glvnd/egl_vendor.d/50_mesa.json"
)
os.environ["MESA_SHADER_CACHE_DISABLE"] = "true"
P, I, U, F = c.c_void_p, c.c_int, c.c_uint, c.c_float
egl = c.CDLL(sorted(glob.glob("/nix/store/*-libglvnd-*/lib/libEGL.so.1"))[-1])
gl = c.CDLL(str(egl._name).replace("libEGL.so.1", "libGLESv2.so.2"))


def fn(lib, name, result, *types):
    f = getattr(lib, name)
    f.restype, f.argtypes = result, types
    return f


def attrs(*values):
    return (I * len(values))(*values)


def require(value, message):
    if not value:
        raise RuntimeError(message)


# EGL 1.5 surfaceless display, ES3 config and a 1x1 pbuffer.
display = fn(egl, "eglGetPlatformDisplay", P, U, P, P)(0x31DD, None, None)
require(fn(egl, "eglInitialize", I, P, P, P)(display, None, None), "EGL initialize")
require(fn(egl, "eglBindAPI", I, U)(0x30A0), "EGL ES API")
config, count = P(), I()
require(
    fn(egl, "eglChooseConfig", I, P, P, P, I, P)(
        display,
        attrs(0x3033, 1, 0x3040, 0x40, 0x3038),
        c.byref(config),
        1,
        c.byref(count),
    )
    and count.value,
    "no ES3 pbuffer config",
)
ctx = fn(egl, "eglCreateContext", P, P, P, P, P)(
    display, config, None, attrs(0x3098, 3, 0x3038)
)
surface = fn(egl, "eglCreatePbufferSurface", P, P, P, P)(
    display, config, attrs(0x3057, 1, 0x3056, 1, 0x3038)
)
require(
    fn(egl, "eglMakeCurrent", I, P, P, P, P)(display, surface, surface, ctx),
    "EGL current",
)
renderer = fn(gl, "glGetString", c.c_char_p, U)(0x1F01).decode()
require(
    ("AMD" in renderer or "Radeon" in renderer) and "llvmpipe" not in renderer.lower(),
    renderer,
)
shader = fn(gl, "glCreateShader", U, U)(0x91B9)
source = c.c_char_p(b"""#version 310 es
layout(local_size_x=64) in;
layout(std430, binding=0) buffer Result { vec4 value[]; };
uniform highp float seed;
void main() {
    uint i=gl_GlobalInvocationID.x;
    highp vec4 x=vec4(float(i)*0.00001, seed, 0.37, 0.73);
    for(int j=0;j<256;j++) x=fract(x.wxyz*1.793+x.zwxy*0.87+0.013);
    value[i]=x;
}""")
fn(gl, "glShaderSource", None, U, I, P, P)(shader, 1, c.byref(source), None)
fn(gl, "glCompileShader", None, U)(shader)
status = I()
fn(gl, "glGetShaderiv", None, U, U, P)(shader, 0x8B81, c.byref(status))
require(status.value, "compute shader compilation")
program = fn(gl, "glCreateProgram", U)()
fn(gl, "glAttachShader", None, U, U)(program, shader)
fn(gl, "glLinkProgram", None, U)(program)
fn(gl, "glGetProgramiv", None, U, U, P)(program, 0x8B82, c.byref(status))
require(status.value, "compute shader link")
if sys.argv[-1] == "probe":
    print(renderer)
    sys.exit(0)
fn(gl, "glUseProgram", None, U)(program)
buf = U()
fn(gl, "glGenBuffers", None, I, P)(1, c.byref(buf))
fn(gl, "glBindBuffer", None, U, U)(0x90D2, buf.value)
fn(gl, "glBufferData", None, U, c.c_ssize_t, P, U)(0x90D2, 1024 * 64 * 16, None, 0x88E8)
fn(gl, "glBindBufferBase", None, U, U, U)(0x90D2, 0, buf.value)
loc = fn(gl, "glGetUniformLocation", I, U, c.c_char_p)(program, b"seed")
uniform = fn(gl, "glUniform1f", None, I, F)
dispatch = fn(gl, "glDispatchCompute", None, U, U, U)
finish = fn(gl, "glFinish", None)
error = fn(gl, "glGetError", U)
i = 0
while True:
    uniform(loc, (i % 1000) / 1000)
    dispatch(1024, 1, 1)
    finish()
    require(error() == 0, "GPU dispatch error")
    i += 1
