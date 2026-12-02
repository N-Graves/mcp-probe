"""Run: python3 -m unittest discover -s tests -v"""
import contextlib, io, json, os, sys, tempfile, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import mcp_probe as mp  # noqa: E402
import fakes  # noqa: E402


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = mp.main(args)
    return code, out.getvalue(), err.getvalue()


class StdioTests(unittest.TestCase):
    def setUp(self):
        fd, self.log = tempfile.mkstemp()
        os.close(fd)

    def tearDown(self):
        os.unlink(self.log)

    def cmd(self):
        return ['--stdio', '--', sys.executable, os.path.join(HERE, 'fakes.py'), 'stdio', self.log]

    def calls(self):
        with open(self.log) as f:
            return f.read().count('called')

    def test_tools_lists_every_page(self):
        code, out, _ = run(['tools', '--json'] + self.cmd())
        self.assertEqual(code, 0)
        self.assertEqual([t['name'] for t in json.loads(out)['tools']], ['status', 'delete_all', 'search', 'oops'])

    def test_read_only_call_runs_and_shows_shape(self):
        code, out, _ = run(['call', 'status', '{}', '--json'] + self.cmd())
        self.assertEqual(code, 0)
        rep = json.loads(out)
        self.assertIn('$.content[0].text: str', rep['shape'])
        self.assertIn('$.items[0].tags: array[1]', rep['text_json_shape'][0])
        self.assertEqual(self.calls(), 1)

    def test_write_tool_is_refused_and_never_called(self):
        code, _, err = run(['call', 'delete_all', '{"confirm":true}'] + self.cmd())
        self.assertEqual(code, 3)
        self.assertIn('refused', err)
        self.assertEqual(self.calls(), 0)

    def test_write_tool_runs_with_flag(self):
        code, _, _ = run(['call', 'delete_all', '{"confirm":true}', '--i-know-this-writes'] + self.cmd())
        self.assertEqual(code, 0)
        self.assertEqual(self.calls(), 1)

    def test_tool_error_gives_nonzero_exit(self):
        self.assertEqual(run(['call', 'oops'] + self.cmd())[0], 1)

    def test_unknown_tool_is_reported(self):
        code, _, err = run(['call', 'nope'] + self.cmd())
        self.assertEqual(code, 2)
        self.assertIn('status', err)

    def test_server_that_dies_is_reported(self):
        code, _, err = run(['tools', '--stdio', '--', sys.executable, '-c', 'import sys; sys.stderr.write("no key"); sys.exit(4)'])
        self.assertEqual(code, 1)
        self.assertIn('no key', err)


class HttpTests(unittest.TestCase):
    def serve(self, **kw):
        srv, seen = fakes.http_server(**kw)
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)
        return 'http://127.0.0.1:%d/mcp' % srv.server_address[1], seen

    def test_sse_reply_is_read_without_waiting_for_stream_end(self):
        url, _ = self.serve(hold_open=True)
        t = time.time()
        code, out, err = run(['call', 'status', '--json', '--http', url, '--timeout', '10'])
        self.assertEqual(code, 0, err)
        self.assertLess(time.time() - t, 2.5)  # each held stream lasts 3 s
        self.assertEqual(json.loads(json.loads(out)['result']['content'][0]['text'])['called'], 'status')

    def test_session_id_and_initialized_are_sent(self):
        url, seen = self.serve()
        self.assertEqual(run(['tools', '--http', url])[0], 0)
        self.assertEqual(seen[0], ('initialize', None))
        self.assertEqual(seen[1], ('notifications/initialized', 'sess-1'))
        self.assertTrue(all(sid == 'sess-1' for _, sid in seen[1:]))
        self.assertEqual(seen[-1], ('DELETE', 'sess-1'))

    def test_plain_json_reply(self):
        url, _ = self.serve(sse=False)
        code, out, _ = run(['tools', '--json', '--http', url])
        self.assertEqual(code, 0)
        self.assertEqual(len(json.loads(out)['tools']), 4)

    def test_write_tool_refused_over_http(self):
        url, seen = self.serve(sse=False)
        self.assertEqual(run(['call', 'delete_all', '--http', url])[0], 3)
        self.assertNotIn('tools/call', [m for m, _ in seen])


class ShapeTests(unittest.TestCase):
    def test_shape(self):
        self.assertEqual(mp.shape({'a': [{'b': None}], 'c': 1}),
                         ['$: object', '$.a: array[1]', '$.a[0]: object', '$.a[0].b: null', '$.c: int'])


if __name__ == '__main__':
    unittest.main()
