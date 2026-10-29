"""Small DNS-SD advertiser for PocketFleet's LAN service (no third-party packages)."""
import re
import ipaddress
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
        self.addresses = self._local_addresses()
        if not self.addresses:
            raise OSError('No active IPv4 LAN interface for mDNS')
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        except (AttributeError, OSError):
            pass
        self.socket.bind(('', PORT))
        for address in self.addresses:
            membership = socket.inet_aton(GROUP) + socket.inet_aton(address)
            self.socket.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, membership)
        self.socket.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
        self.socket.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
        self.send_lock = threading.Lock()
        self.socket.settimeout(1)
        self.running = True
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._serve, daemon=True, name='pocketfleet-mdns')
        self.thread.start()
        self.announce_thread = threading.Thread(target=self._announce_periodically, daemon=True, name='pocketfleet-mdns-announce')
        self.announce_thread.start()

    @staticmethod
    def _local_addresses():
        addresses = set()
        for result in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET, socket.SOCK_DGRAM):
            address = result[4][0]
            parsed = ipaddress.ip_address(address)
            if parsed.is_private and not parsed.is_loopback and not parsed.is_link_local:
                addresses.add(address)
        return sorted(addresses)

    def _record(self, name, kind, data, flush=False):
        record_class = 0x8001 if flush else 1
        return _name(name) + struct.pack('!HHIH', kind, record_class, 120, len(data)) + data

    def _packet(self, address):
        ptr = self._record(SERVICE, 12, _name(self.instance))
        srv_data = struct.pack('!HHH', 0, 0, self.port) + _name(self.host)
        srv = self._record(self.instance, 33, srv_data, True)
        txt_items = (b'path=/api/devices', b'version=0.4.0')
        txt_data = b''.join(bytes((len(item),)) + item for item in txt_items)
        txt = self._record(self.instance, 16, txt_data, True)
        address_record = self._record(self.host, 1, socket.inet_aton(address), True)
        header = struct.pack('!HHHHHH', 0, 0x8400, 0, 1, 0, 3)
        return header + ptr + srv + txt + address_record

    def _announce(self):
        with self.send_lock:
            for address in self.addresses:
                try:
                    self.socket.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(address))
                    self.socket.sendto(self._packet(address), (GROUP, PORT))
                except OSError:
                    continue

    def _announce_periodically(self):
        while self.running:
            self._announce()
            if self.stop_event.wait(60):
                return

    def _serve(self):
        while self.running:
            try:
                query, peer = self.socket.recvfrom(9000)
                lowered = query.lower()
                if b'_pocketfleet' in lowered and b'_tcp' in lowered:
                    self._announce()
            except socket.timeout:
                continue
            except OSError:
                break

    def close(self):
        self.running = False
        self.stop_event.set()
        try:
            self.socket.close()
        except OSError:
            pass
        self.thread.join(timeout=2)
        self.announce_thread.join(timeout=2)
