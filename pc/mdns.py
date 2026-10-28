"""Small DNS-SD advertiser for PocketFleet's LAN service (no third-party packages)."""
import re
import socket
import struct
import threading

GROUP = '224.0.0.251'
PORT = 5353
SERVICE = '_pocketfleet._tcp.local'


def _name(value):
    return b''.join(bytes((len(part),)) + part.encode('utf-8') for part in value.rstrip('.').split('.')) + b'\0'


class Advertiser:
    def __init__(self, port):
        self.port = int(port)
        self.hostname = re.sub(r'[^a-z0-9-]+', '-', socket.gethostname().lower()).strip('-') or 'computer'
        self.host = self.hostname + '.local'
        self.instance = self.hostname + ' PocketFleet.' + SERVICE
        self.address = self._local_address()
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        except (AttributeError, OSError):
            pass
        self.socket.bind(('', PORT))
        membership = socket.inet_aton(GROUP) + socket.inet_aton('0.0.0.0')
        self.socket.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, membership)
        self.socket.settimeout(1)
        self.running = True
        self.thread = threading.Thread(target=self._serve, daemon=True, name='pocketfleet-mdns')
        self.thread.start()
        self._announce()

    @staticmethod
    def _local_address():
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect(('192.0.2.1', 9))
            return probe.getsockname()[0]
        finally:
            probe.close()

    def _record(self, name, kind, data, flush=False):
        record_class = 0x8001 if flush else 1
        return _name(name) + struct.pack('!HHIH', kind, record_class, 120, len(data)) + data

    def _packet(self):
        ptr = self._record(SERVICE, 12, _name(self.instance))
        srv_data = struct.pack('!HHH', 0, 0, self.port) + _name(self.host)
        srv = self._record(self.instance, 33, srv_data, True)
        txt_items = (b'path=/api/devices', b'version=0.3.0')
        txt_data = b''.join(bytes((len(item),)) + item for item in txt_items)
        txt = self._record(self.instance, 16, txt_data, True)
        address = self._record(self.host, 1, socket.inet_aton(self.address), True)
        header = struct.pack('!HHHHHH', 0, 0x8400, 0, 1, 0, 3)
        return header + ptr + srv + txt + address

    def _announce(self):
        try:
            self.socket.sendto(self._packet(), (GROUP, PORT))
        except OSError:
            pass

    def _serve(self):
        packet = self._packet()
        while self.running:
            try:
                query, peer = self.socket.recvfrom(9000)
                if peer[0] == self.address:
                    continue
                lowered = query.lower()
                if b'_pocketfleet' in lowered and b'_tcp' in lowered:
                    self.socket.sendto(packet, (GROUP, PORT))
            except socket.timeout:
                continue
            except OSError:
                break

    def close(self):
        self.running = False
        try:
            self.socket.close()
        except OSError:
            pass
        self.thread.join(timeout=2)
