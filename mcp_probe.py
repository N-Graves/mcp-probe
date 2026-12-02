#!/usr/bin/env python3
"""mcp-probe: see what an MCP server really returns before writing code against it.

  mcp_probe.py tools  --stdio -- node server.js
  mcp_probe.py tools  --http http://127.0.0.1:8182/mcp
  mcp_probe.py call status '{}' --http http://127.0.0.1:8182/mcp
  mcp_probe.py call delete_thing '{"id":1}' --stdio -- ... --i-know-this-writes

`call` refuses any tool whose annotations lack readOnlyHint: true, unless
--i-know-this-writes is given. Output: raw result plus a key-path shape summary.
Python stdlib only.
"""
import argparse, json, os, select, subprocess, sys, time, urllib.request

PROTOCOL = '2025-06-18'
CLIENT = {'name': 'mcp-probe', 'version': '0.1'}


class ProbeError(Exception):
    pass


# ------------------------------------------------------------------ transports

class Stdio:
    def __init__(self, argv, timeout=30, env=None, cwd=None):
        self.timeout = timeout
        self.p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  env=env, cwd=cwd, start_new_session=True)
        self.buf = b''

    def _readline(self, deadline):
        while b'\n' not in self.buf:
            left = deadline - time.time()
            if left <= 0:
                raise ProbeError('timed out waiting for the server')
            r, _, _ = select.select([self.p.stdout], [], [], left)
            if not r:
                continue
            chunk = os.read(self.p.stdout.fileno(), 65536)
            if not chunk:
                err = self.p.stderr.read().decode(errors='replace').strip()[-500:]
                raise ProbeError('server exited (code %s): %s' % (self.p.wait(), err or 'no stderr'))
            self.buf += chunk
        line, self.buf = self.buf.split(b'\n', 1)
        return line

    def send(self, msg):
        self.p.stdin.write((json.dumps(msg) + '\n').encode())
        self.p.stdin.flush()

    def request(self, msg):
        self.send(msg)
        deadline = time.time() + self.timeout
        while True:
            line = self._readline(deadline).strip()
            if not line:
                continue
            try:
                got = json.loads(line)
            except ValueError:
                continue  # servers that log to stdout
            if got.get('id') == msg['id']:
                return got

    def close(self):
        for s in (self.p.stdin, self.p.stdout, self.p.stderr):
            try:
                s.close()
            except Exception:
                pass
        if self.p.poll() is None:
            self.p.terminate()
            try:
                self.p.wait(5)
            except subprocess.TimeoutExpired:
                self.p.kill()
                self.p.wait()


class Http:
    """Streamable HTTP: POST each message; JSON or SSE reply; keep Mcp-Session-Id."""

    def __init__(self, url, timeout=30, headers=None):
        self.url, self.timeout = url, timeout
        self.headers = dict(headers or {})
        self.session = None

    def _post(self, msg):
        h = {'Content-Type': 'application/json', 'Accept': 'application/json, text/event-stream',
             'MCP-Protocol-Version': PROTOCOL}
        h.update(self.headers)
        if self.session:
            h['Mcp-Session-Id'] = self.session
        req = urllib.request.Request(self.url, data=json.dumps(msg).encode(), headers=h, method='POST')
        try:
            resp = urllib.request.urlopen(req, timeout=self.timeout)
        except urllib.error.HTTPError as e:
            raise ProbeError('HTTP %d: %s' % (e.code, e.read()[:300].decode(errors='replace')))
        sid = resp.headers.get('Mcp-Session-Id')
        if sid:
            self.session = sid
        return resp

    def send(self, msg):
        self._post(msg).close()

    def request(self, msg):
        resp = self._post(msg)
        try:
            ctype = resp.headers.get('Content-Type', '')
            if 'text/event-stream' in ctype:
                return self._first_sse_reply(resp, msg['id'])
            return json.loads(resp.read())
        finally:
            resp.close()

    @staticmethod
    def _first_sse_reply(resp, want_id):
        # read line by line: the stream may stay open after the reply we need
        data = []
        while True:
            raw = resp.readline()
            if not raw:
                raise ProbeError('event stream ended before a reply')
            line = raw.decode().rstrip('\r\n')
            if line.startswith('data:'):
                data.append(line[5:].lstrip(' '))
            elif line == '' and data:
                got = json.loads('\n'.join(data))
                data = []
                if got.get('id') == want_id:
                    return got

    def close(self):
        if self.session:
            h = {'Mcp-Session-Id': self.session}
            h.update(self.headers)
            try:
                urllib.request.urlopen(urllib.request.Request(self.url, headers=h, method='DELETE'), timeout=5).close()
            except Exception:
                pass


# ------------------------------------------------------------------ client

class Client:
    def __init__(self, transport):
        self.t, self.n = transport, 0

    def rpc(self, method, params=None):
        self.n += 1
        msg = {'jsonrpc': '2.0', 'id': self.n, 'method': method}
        if params is not None:
            msg['params'] = params
        got = self.t.request(msg)
        if 'error' in got:
            raise ProbeError('%s: %s' % (method, json.dumps(got['error'])[:500]))
        return got.get('result')

    def start(self):
        info = self.rpc('initialize', {'protocolVersion': PROTOCOL, 'capabilities': {}, 'clientInfo': CLIENT})
        self.t.send({'jsonrpc': '2.0', 'method': 'notifications/initialized'})
        return info

    def tools(self):
        out, cursor = [], None
        while True:
            res = self.rpc('tools/list', {'cursor': cursor} if cursor else {})
            out += res.get('tools') or []
            cursor = res.get('nextCursor')
            if not cursor:
                return out

    def call(self, name, args):
        return self.rpc('tools/call', {'name': name, 'arguments': args})


def is_read_only(tool):
    return (tool.get('annotations') or {}).get('readOnlyHint') is True


def shape(value, path='$', out=None):
    """Key paths with types: what code written against this result must expect."""
    out = [] if out is None else out
    if isinstance(value, dict):
        out.append('%s: object' % path)
        for k, v in value.items():
            shape(v, '%s.%s' % (path, k), out)
    elif isinstance(value, list):
        out.append('%s: array[%d]' % (path, len(value)))
        if value:
            shape(value[0], path + '[0]', out)
    else:
        out.append('%s: %s' % (path, type(value).__name__ if value is not None else 'null'))
    return out


def unwrap(result):
    """MCP results put JSON inside content[].text; show that shape too."""
    inner = []
    for c in (result or {}).get('content') or []:
        if c.get('type') == 'text':
            try:
                inner.append(json.loads(c['text']))
            except (ValueError, TypeError):
                pass
    return inner


# ------------------------------------------------------------------ main

def build_transport(a):
    if a.http:
        headers = dict(h.split(':', 1) for h in a.header or [])
        return Http(a.http, timeout=a.timeout, headers={k.strip(): v.strip() for k, v in headers.items()})
    if not a.command:
        raise ProbeError('give --http URL or --stdio -- command ...')
    return Stdio(a.command, timeout=a.timeout)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    command = []
    if '--' in argv:
        i = argv.index('--')
        argv, command = argv[:i], argv[i + 1:]
    ap = argparse.ArgumentParser(prog='mcp-probe')
    ap.add_argument('action', choices=['tools', 'call'])
    ap.add_argument('tool', nargs='?')
    ap.add_argument('arguments', nargs='?', default='{}')
    ap.add_argument('--http')
    ap.add_argument('--stdio', action='store_true')
    ap.add_argument('--header', action='append', help='Name: value (HTTP only)')
    ap.add_argument('--timeout', type=float, default=30)
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--i-know-this-writes', action='store_true')
    a = ap.parse_args(argv)
    a.command = command
    try:
        args = json.loads(a.arguments)
    except ValueError as e:
        print('arguments are not JSON: %s' % e, file=sys.stderr)
        return 2
    t = None
    try:
        t = build_transport(a)
        c = Client(t)
        info = c.start()
        tools = c.tools()
        if a.action == 'tools':
            if a.json:
                print(json.dumps({'server': info.get('serverInfo'), 'tools': tools}, indent=1))
            else:
                print('%s: %d tool(s)' % ((info.get('serverInfo') or {}).get('name', '?'), len(tools)))
                for tl in tools:
                    req = (tl.get('inputSchema') or {}).get('required') or []
                    print('  %-32s %s  args=%s' % (tl['name'], 'RO' if is_read_only(tl) else '--', ','.join(req) or '-'))
            return 0
        tool = next((x for x in tools if x['name'] == a.tool), None)
        if tool is None:
            print('no tool %r; have: %s' % (a.tool, ', '.join(x['name'] for x in tools)), file=sys.stderr)
            return 2
        if not is_read_only(tool) and not a.i_know_this_writes:
            print('refused: %s is not annotated readOnlyHint: true. '
                  'Re-run with --i-know-this-writes only if you mean it.' % a.tool, file=sys.stderr)
            return 3
        res = c.call(a.tool, args)
        report = {'result': res, 'shape': shape(res), 'text_json_shape': [shape(x) for x in unwrap(res)]}
        if a.json:
            print(json.dumps(report, indent=1))
        else:
            print(json.dumps(res, indent=1)[:20000])
            print('\n-- shape')
            print('\n'.join(report['shape']))
            for s in report['text_json_shape']:
                print('\n-- shape of JSON inside content[].text')
                print('\n'.join(s))
        return 1 if (res or {}).get('isError') else 0
    except ProbeError as e:
        print('error: %s' % e, file=sys.stderr)
        return 1
    finally:
        if t:
            t.close()


if __name__ == '__main__':
    sys.exit(main())
