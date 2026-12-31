"""A bounded buffer for the tab's audio. The engine holds its lock during changes."""

from collections import deque
from dataclasses import dataclass, replace

from .asr import PCM_BYTES_PER_SECOND

MAX_BATCH = 16 * PCM_BYTES_PER_SECOND
MAX_GAP_MS = 150


@dataclass(frozen=True, slots=True)
class Packet:
    video_id: str
    start: int
    rate: float
    pcm: bytes
    epoch: int
    session: str = ""

    @property
    def duration_ms(self):
        return len(self.pcm) * self.rate * 1000 / PCM_BYTES_PER_SECOND

    def joined(self, other):
        # API results cover a single utterance. Only batch already queued local
        # audio, without crossing a seek, pause, language or playback rate change.
        if self.session or other.session:
            return None
        if (self.video_id, self.rate, self.epoch) != (other.video_id, other.rate, other.epoch):
            return None
        if len(self.pcm) + len(other.pcm) > MAX_BATCH:
            return None
        if abs(self.start + self.duration_ms - other.start) > MAX_GAP_MS:
            return None
        return replace(self, pcm=self.pcm + other.pcm)


class LiveQueue:
    def __init__(self):
        self._packets: deque[Packet] = deque(maxlen=90)
        # A response can be lost after the server accepted a packet. Remember
        # identifiers independently of batching and the eventual recognition result.
        self._received = deque(maxlen=256)
        self._catch_up = False

    def __len__(self):
        return len(self._packets)

    def append(self, packet: Packet, delivery: str = "") -> str | None:
        """Return the affected video's id if the oldest packet was displaced."""
        if delivery:
            key = (packet.video_id, delivery)
            if key in self._received:
                return None
            self._received.append(key)
        queue = self._packets
        dropped = queue[0].video_id if len(queue) == queue.maxlen else None
        queue.append(packet)
        return dropped

    def discard(self, video_id: str):
        self._packets = deque(
            (p for p in self._packets if p.video_id != video_id), maxlen=self._packets.maxlen
        )

    def pending_seconds(self, packet: Packet):
        return (
            sum(
                len(p.pcm) for p in self._packets if p.video_id == packet.video_id and p.epoch == packet.epoch
            )
            // PCM_BYTES_PER_SECOND
        )

    def take(self) -> Packet | None:
        """In a burst alternate between the live edge and the oldest speech."""
        queue = self._packets
        if not queue:
            return None
        recent = len(queue) >= 4 and not self._catch_up
        self._catch_up = recent
        take = queue.pop if recent else queue.popleft
        packet = take()
        while queue:
            combined = queue[-1].joined(packet) if recent else packet.joined(queue[0])
            if combined is None:
                break
            take()
            packet = combined
        return packet
