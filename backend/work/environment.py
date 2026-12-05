"""Read-only capability discovery inside the existing offline Work sandbox."""
import json
import shlex
import time

PROBE = r'''import shutil, os, json, subprocess
names='bash python3 gcc g++ clang cmake make ninja git node npm pkg-config zip unzip tar gzip Xvfb'.split()
tools={n:bool(shutil.which(n)) for n in names}
headers={n:os.path.isfile(p) for n,p in {'x11':'/usr/include/X11/Xlib.h','fltk':'/usr/include/FL/Fl.H','sdl2':'/usr/include/SDL2/SDL.h','gtk3':'/usr/include/gtk-3.0/gtk/gtk.h'}.items()}
libs={}
for n in ('x11','fltk','sdl2','gtk+-3.0'):
 libs[n]=('unknown' if not tools['pkg-config'] else 'available' if subprocess.run(['pkg-config','--exists',n],timeout=3).returncode==0 else 'not_registered')
verified={}
import tempfile
with tempfile.TemporaryDirectory(dir='/scratch') as tmp:
 for compiler in ('gcc','g++'):
  if not tools[compiler]:verified[compiler]='missing';continue
  suffix='cpp' if compiler=='g++' else 'c';src=tmp+'/probe.'+suffix;out=tmp+'/probe'
  with open(src,'w') as f:f.write('int main(){return 0;}')
  built=subprocess.run([compiler,src,'-o',out],capture_output=True,timeout=10)
  verified[compiler]='usable' if built.returncode==0 and subprocess.run([out],timeout=3).returncode==0 else 'failed'
print(json.dumps({'toolchains':verified,'executables':tools,'development_headers':headers,'linker_configuration':libs,'verified_toolchain':verified.get('g++')=='usable'}))'''


async def discover(runtime, project):
    # Inspect the image ID on every lookup, so replacing a tag invalidates the cache.
    import asyncio
    from .development import image_for
    proc = await asyncio.create_subprocess_exec('podman', 'image', 'inspect', '--format', '{{.Id}}', image_for(runtime.cfg,project), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), 5)
    except BaseException:
        if proc.returncode is None:
            try:proc.kill()
            except ProcessLookupError:pass
            await proc.wait()
        raise
    if proc.returncode:
        return {'status': 'unknown', 'reason': 'image_identity_unavailable'}
    identity = out.decode().strip()
    key = 'work_environment_v2:' + identity
    cache = runtime.store.db.get_preferences().get(key)
    if cache:
        return cache
    result = await runtime.run_command(project, 'python3 -c ' + shlex.quote(PROBE), actor='environment', timeout_s=20)
    if not result['ok']:
        return {'status':'unknown','reason':'probe_failed'}
    manifest = json.loads(result['stdout'])
    manifest.update(image_id=identity, discovered_at=time.time(), schema_version=2)
    runtime.store.db.set_preference(key, manifest)
    return manifest
