"""Fake MCP servers for tests. stdio: python3 fakes.py stdio"""
import http.server, json, sys, threading, time

TOOLS = [
    {'name': 'status', 'annotations': {'readOnlyHint': True}, 'inputSchema': {'type': 'object'}},
    {'name': 'delete_all', 'annotations': {'destructiveHint': True}, 'inputSchema': {'type': 'object', 'required': ['confirm']}},
    {'name': 'search', 'annotations': {'readOnlyHint': True}, 'inputSchema': {'type': 'object', 'required': ['q']}},
    {'name': 'oops', 'annotations': {'readOnlyHint': True}, 'inputSchema': {'type': 'object'}},
]
CALLS = []


def handle(msg, state):
    m = msg.get('method')
    if m == 'notifications/initialized':
        state['ready'] = True
        return None
    if 'id' not in msg:
        return None
    if m == 'initialize':
        res = {'protocolVersion': '2025-06-18', 'capabilities': {'tools': {}}, 'serverInfo': {'name': 'fake', 'version': '1'}}
    elif not state.get('ready'):
        return {'jsonrpc': '2.0', 'id': msg['id'], 'error': {'code': -32002, 'message': 'not initialized'}}
    elif m == 'tools/list':
        start = int((msg.get('params') or {}).get('cursor') or 0)
        res = {'tools': TOOLS[start:start + 2]}
        if start + 2 < len(TOOLS):
            res['nextCursor'] = str(start + 2)
    elif m == 'tools/call':
        name = msg['params']['name']
        CALLS.append(name)
        if name == 'oops':
            res = {'isError': True, 'content': [{'type': 'text', 'text': 'bad'}]}
        else:
            body = {'ok': True, 'called': name, 'items': [{'id': 1, 'tags': ['a']}]}
            res = {'content': [{'type': 'text', 'text': json.dumps(body)}]}
    else:
        return {'jsonrpc': '2.0', 'id': msg['id'], 'error': {'code': -32601, 'message': 'no such method'}}
    return {'jsonrpc': '2.0', 'id': msg['id'], 'result': res}


def run_stdio():
    state = {}
    sys.stdout.write('a log line that is not JSON\n')
    sys.stdout.flush()
    for line in sys.stdin:
        out = handle(json.loads(line), state)
        if out is not None:
            if out.get('result', {}).get('content'):
                with open(sys.argv[2], 'a') if len(sys.argv) > 2 else open('/dev/null', 'w') as f:
                    f.write('called\n')
            sys.stdout.write(json.dumps(out) + '\n')
            sys.stdout.flush()


def http_server(sse=True, hold_open=True):
    """Streamable HTTP. With hold_open the SSE stream stays open after the reply."""
    sessions = {}
    seen = []

    class H(http.server.BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, *a):
            pass

        def do_DELETE(self):
            seen.append(('DELETE', self.headers.get('Mcp-Session-Id')))
            self.send_response(204)
            self.send_header('Content-Length', '0')
            self.end_headers()

        def do_POST(self):
            msg = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            sid = self.headers.get('Mcp-Session-Id')
            seen.append((msg.get('method'), sid))
            if msg.get('method') == 'initialize':
                sid = 'sess-%d' % (len(sessions) + 1)
                sessions[sid] = {}
            elif sid not in sessions:
                self.send_response(400)
                self.send_header('Content-Length', '10')
                self.end_headers()
                self.wfile.write(b'no session')
                return
            out = handle(msg, sessions[sid])
            if out is None:
                self.send_response(202)
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            if not sse:
                body = json.dumps(out).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Mcp-Session-Id', sid)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Mcp-Session-Id', sid)
            self.send_header('Connection', 'close')
            self.end_headers()
            # a progress notification first, split over two data: lines, then the reply
            self.wfile.write(b': comment\n')
            self.wfile.write(b'event: message\ndata: {"jsonrpc":"2.0",\ndata: "method":"notifications/progress"}\n\n')
            self.wfile.write(('event: message\ndata: %s\n\n' % json.dumps(out)).encode())
            self.wfile.flush()
            if hold_open:
                time.sleep(3)  # a client that reads to EOF waits here

    srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, seen


if __name__ == '__main__':
    run_stdio()
