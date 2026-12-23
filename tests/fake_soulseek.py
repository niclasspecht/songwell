"""A tiny Soulseek server for tests: clients on this machine can log in, search each other and exchange files."""
from __future__ import annotations

import socketserver
import struct
import threading

LOGIN, SET_PORT, PEER_ADDRESS, WATCH, STATUS, CONNECT, SEARCH, PING, STATS, PRIVILEGES = 1, 2, 3, 5, 7, 18, 26, 32, 36, 92
LOCALHOST = bytes([1, 0, 0, 127])


def text(value: str) -> bytes:
    raw = value.encode()
    return struct.pack("<I", len(raw)) + raw


def number(value: int) -> bytes:
    return struct.pack("<I", value)


class Reader:
    def __init__(self, data: bytes):
        self.data, self.offset = data, 0

    def number(self) -> int:
        self.offset += 4
        return struct.unpack_from("<I", self.data, self.offset - 4)[0]

    def text(self) -> str:
        length = self.number()
        self.offset += length
        return self.data[self.offset - length:self.offset].decode()


class Client(socketserver.BaseRequestHandler):
    name, port = "", 0

    def send(self, code: int, *parts: bytes):
        body = number(code) + b"".join(parts)
        with self.server.lock:
            self.request.sendall(number(len(body)) + body)

    def receive(self, count: int) -> bytes:
        data = b""
        while len(data) < count:
            part = self.request.recv(count - len(data))
            if not part:
                raise ConnectionError
            data += part
        return data

    def handle(self):
        try:
            while True:
                message = Reader(self.receive(struct.unpack("<I", self.receive(4))[0]))
                self.answer(message.number(), message)
        except OSError:
            pass
        finally:
            self.server.clients.pop(self.name, None)

    def answer(self, code: int, message: Reader):
        clients = self.server.clients
        if code == LOGIN:
            self.name = message.text()
            clients[self.name] = self
            self.server.logins.append(self.name)
            self.send(LOGIN, b"\1", text("Welcome"), LOCALHOST, text("0" * 32), b"\0")
        elif code == SET_PORT:
            self.port = message.number()
        elif code == PEER_ADDRESS:
            name = message.text()
            self.send(code, text(name), LOCALHOST if name in clients else bytes(4), number(clients[name].port if name in clients else 0))
        elif code == WATCH:
            name = message.text()
            self.send(code, text(name), b"\1", number(2), number(1_000_000), number(5) + number(0), number(9), number(2), text("DE"))
        elif code == STATUS:
            name = message.text()
            self.send(code, text(name), number(2 if name in clients else 0), b"\0")
        elif code == STATS:
            self.send(code, text(message.text()), number(1_000_000), number(5) + number(0), number(9), number(2))
        elif code == SEARCH:
            token, query = message.number(), message.text()
            self.server.searches.append(query)
            for client in list(clients.values()):
                if client is not self:
                    client.send(SEARCH, text(self.name), number(token), text(query))
        elif code == CONNECT:
            token, name, kind = message.number(), message.text(), message.text()
            if name in clients:
                clients[name].send(CONNECT, text(self.name), text(kind), LOCALHOST, number(self.port), number(token), b"\0")
        elif code == PRIVILEGES:
            self.send(code, number(0))
        elif code == PING:
            self.send(code)


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = daemon_threads = True

    def __init__(self, port: int):
        super().__init__(("127.0.0.1", port), Client)
        self.clients, self.searches, self.logins, self.lock = {}, [], [], threading.RLock()


def start(port: int) -> Server:
    server = Server(port)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
