"""Reconcile CUBIC on eligible user-owned LAN sockets without changing host defaults.

The controller is stateless: no unbounded socket history or host files. Set
POLICY_CC=bbr and let reconciliation complete before removing the controller
when rolling back. Termination leaves the desired socket policy in place.
"""
import collections
import ctypes
import errno
import json
import os
import pathlib
import signal
import socket
import sys
import threading
import time

PEERS=set(os.environ.get('CLUSTER_NODE_IPS','192.168.1.16,192.168.1.17,192.168.1.18,192.168.1.19,192.168.1.20,192.168.1.21').split(','))
MANAGED={'bbr','cubic'}
GONE={errno.ENOENT,errno.ESRCH,errno.EBADF}
PROC_FD=os.open('/proc',os.O_RDONLY|os.O_DIRECTORY)
libc=ctypes.CDLL(None,use_errno=True)
libc.syscall.restype=ctypes.c_long
READY=pathlib.Path('/run/lan-tcp-policy/ready')
STOP=threading.Event()
def read_proc(path):
 fd=os.open(path,os.O_RDONLY,dir_fd=PROC_FD)
 with os.fdopen(fd) as f:return f.read()
def starttime(pid):return read_proc(str(pid)+'/stat').rsplit(')',1)[1].split()[19]
def targets():
 roles={}; proxy_candidates=[]; selected_ns=set()
 for name in os.listdir(PROC_FD):
  if not name.isdigit():continue
  try:
   comm=read_proc(name+'/comm').strip();ns=os.readlink(name+'/ns/net',dir_fd=PROC_FD)
   if comm in ['ceph-osd','radosgw','haproxy']:
    roles[int(name)]=(comm,ns)
    if comm in ['radosgw','haproxy']:selected_ns.add(ns)
   elif comm=='linkerd2-proxy':proxy_candidates.append((int(name),comm,ns))
  except OSError:pass
 for pid,comm,ns in proxy_candidates:
  if ns in selected_ns:roles[pid]=(comm,ns)
 if not roles:raise RuntimeError('No target process visible')
 out=[];tables={}
 for pid,(comm,ns) in roles.items():
  try:
   if ns not in tables:
    entries=[]
    for family in ['tcp','tcp6']:
     for l in read_proc(str(pid)+'/net/'+family).splitlines()[1:]:
      f=l.split()
      if f[3]!='01':continue
      ip,port=f[2].split(':')
      if family=='tcp':ip=socket.inet_ntoa(bytes.fromhex(ip)[::-1])
      else:
       raw=b''.join(bytes.fromhex(ip[i:i+8])[::-1] for i in range(0,32,8))
       if raw[:12]!=bytes(10)+b'\xff\xff':continue
       ip=socket.inet_ntoa(raw[12:])
      entries.append((int(f[9]),ip,int(port,16),f[1]))
    tables[ns]=entries
   peers={}
   for inode,ip,port,local in tables[ns]:
    lan=ip in PEERS or ip.startswith('192.168.1.') or ip.startswith('10.44.')
    if not lan or ip.startswith('127.') or port in [3300,6789]:continue
    if comm=='ceph-osd' and (ip==os.environ.get('NODE_IP') or not (6800<=int(local.split(':')[1],16)<=7300 or 6800<=port<=7300)):continue
    # All remote LAN sockets owned by the selected RGW/ingress processes.
    peers[inode]={'peer_ip':ip,'peer_port':port,'local_address_hex':local,'process':comm,'netns':ns}
   born=starttime(pid);fddir=os.open(str(pid)+'/fd',os.O_RDONLY|os.O_DIRECTORY,dir_fd=PROC_FD)
   try:
    for f in os.listdir(fddir):
     try:link=os.readlink(f,dir_fd=fddir)
     except OSError:continue
     if not link.startswith('socket:['):continue
     inode=int(link[8:-1])
     if inode in peers:out.append({'pid':pid,'pid_starttime':born,'fd':int(f),'inode':inode,**peers[inode]})
   finally:os.close(fddir)
  except OSError:continue
 return out

def access(row,desired=None):
 if starttime(row['pid'])!=row['pid_starttime']:raise ProcessLookupError(errno.ESRCH,'PID reused')
 pfd=os.pidfd_open(row['pid'],0)
 try:fd=libc.syscall(438,pfd,row['fd'],0)
 finally:os.close(pfd)
 if fd<0:
  e=ctypes.get_errno();raise OSError(e,os.strerror(e))
 try:
  if os.fstat(fd).st_ino!=row['inode']:raise FileNotFoundError(errno.ENOENT,'Socket FD reused')
  s=socket.socket(fileno=fd);fd=None
  with s:
   old=s.getsockopt(socket.IPPROTO_TCP,socket.TCP_CONGESTION,32).split(b'\0')[0].decode()
   if desired is not None:
    s.setsockopt(socket.IPPROTO_TCP,socket.TCP_CONGESTION,desired.encode())
    actual=s.getsockopt(socket.IPPROTO_TCP,socket.TCP_CONGESTION,32).split(b'\0')[0].decode()
    if actual!=desired:raise RuntimeError('CC verification failed')
   return old
 finally:
  if fd is not None:os.close(fd)

def reconcile(desired,apply=False):
    counts=collections.Counter();roles={};changed=0;errors=[]
    for row in targets():
        try:
            current=access(row)
            if apply and current in MANAGED and current!=desired:
                access(row,desired);current=access(row);changed+=1
            counts[current]+=1
            role=roles.setdefault(row['process'],collections.Counter());role[current]+=1
        except OSError as error:
            if error.errno not in GONE:errors.append({'type':type(error).__name__,'errno':error.errno})
        except Exception as error:errors.append({'type':type(error).__name__})
    return {'algorithms':dict(counts),'by_process':{k:dict(v)for k,v in roles.items()},'changed':changed,'errors':errors}

def main():
    desired=os.environ.get('POLICY_CC','cubic')
    if desired not in MANAGED:raise SystemExit('POLICY_CC must be cubic or bbr')
    if sys.argv[1:]==['--audit']:
        print(json.dumps(reconcile(desired)));return
    if sys.argv[1:]!=['--reconcile']:raise SystemExit('Use --audit or --reconcile')
    interval=float(os.environ.get('INTERVAL_SECONDS','0.5'))
    if not .25<=interval<=60:raise SystemExit('Invalid interval')
    if not os.environ.get('NODE_IP'):raise SystemExit('NODE_IP is required')
    signal.signal(signal.SIGTERM,lambda *_:STOP.set());signal.signal(signal.SIGINT,lambda *_:STOP.set())
    last_log=0;total_changed=0
    try:
        while not STOP.is_set():
            try:
                result=reconcile(desired,True);total_changed+=result['changed']
                if result['errors']:READY.unlink(missing_ok=True)
                else:READY.write_text('ready\n')
                if time.monotonic()-last_log>=60:
                    print(json.dumps({'policy':desired,'node':os.environ['NODE_IP'],'changed_since_log':total_changed,**{k:v for k,v in result.items()if k!='changed'}}),flush=True)
                    total_changed=0;last_log=time.monotonic()
            except Exception as error:
                READY.unlink(missing_ok=True)
                if time.monotonic()-last_log>=10:
                    print(json.dumps({'error':type(error).__name__,'node':os.environ['NODE_IP']}),flush=True);last_log=time.monotonic()
            STOP.wait(interval)
    finally:READY.unlink(missing_ok=True)

if __name__=='__main__':main()
