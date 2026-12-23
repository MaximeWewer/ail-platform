"""A forum for the members only, and a SOCKS5 proxy, for tests/nodriver.sh. Prints one line per login."""
import http.cookies
import http.server
import socket
import socketserver
import threading
import urllib.parse

FORM = """<title>Forum - Login</title><form method=post action=/member.php><input name=username><input type=password name=password>
<input type=checkbox name=remember><input type=hidden name=my_token><button type=button role=checkbox style="width:200px;height:50px"
onclick="this.form.querySelector('[name=my_token]').value='human'">I am human</button><input type=submit value=Login></form>"""

# A check at the door, for members too. The page that follows does not tell who is logged in.
DOOR = """<title>Forum | Verify Humanity</title><altcha-widget><input type=checkbox
onclick="document.cookie='pass=1; path=/; max-age=3600';setTimeout(()=>location='/landing',300)"></altcha-widget>"""


class Forum(http.server.BaseHTTPRequestHandler):
    def page(self, body, cookie=None, code=200):
        self.send_response(code)
        self.send_header('Content-Type', 'text/html')
        if cookie:  # a session cookie: the browser forgets it when it stops
            self.send_header('Set-Cookie', cookie)
        self.end_headers()
        self.wfile.write((body + 'text ' * 100).encode())

    def do_GET(self):
        cookies = http.cookies.SimpleCookie(self.headers.get('Cookie', ''))
        if self.path.startswith('/member.php'):
            self.page(FORM)
        elif self.path == '/landing':
            self.page('<title>Forum</title>Welcome')
        elif self.path == '/door' and 'pass' not in cookies:
            self.page(DOOR)
        elif 'sid' in cookies and cookies['sid'].value == 'member':
            self.page('<title>Section</title><a href="/member.php?action=logout">out</a> for the members')
        else:
            self.page('<title>Forum</title>You are not logged in')

    def do_POST(self):
        form = dict(urllib.parse.parse_qsl(self.rfile.read(int(self.headers['Content-Length'])).decode()))
        good = (form.get('username'), form.get('password'), form.get('my_token')) == ('bob', 'p"a\'ss</x>', 'human')
        print('login', 'accepted' if good else 'refused', flush=True)
        if good:
            self.page('<a href="/member.php?action=logout">out</a>', 'sid=member; Path=/; HttpOnly')
        else:
            self.page('<title>Forum</title>wrong password')

    def log_message(self, *_):
        pass


class Socks(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.recv(1 + 1 + self.request.recv(2, socket.MSG_PEEK)[1])
        self.request.sendall(b'\x05\x00')
        kind = self.request.recv(4)[3]
        name = self.request.recv(self.request.recv(1)[0]).decode() if kind == 3 else socket.inet_ntoa(self.request.recv(4))
        port = int.from_bytes(self.request.recv(2))
        with socket.create_connection((name, port)) as target:
            self.request.sendall(b'\x05\x00\x00\x01' + bytes(6))
            threading.Thread(target=self.copy, args=(target, self.request), daemon=True).start()
            self.copy(self.request, target)

    @staticmethod
    def copy(source, target):
        try:
            while data := source.recv(65536):
                target.sendall(data)
            target.shutdown(socket.SHUT_WR)
        except OSError:
            pass


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = daemon_threads = True

    def handle_error(self, *_):  # the browser also asks for names that do not exist here
        pass


threading.Thread(target=Server(('', 1080), Socks).serve_forever, daemon=True).start()
http.server.ThreadingHTTPServer(('', 80), Forum).serve_forever()
