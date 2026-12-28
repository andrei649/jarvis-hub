"""Hears a wake word with a microWakeWord model, in numpy alone (H533, H602).

A microWakeWord model is a small streaming network in a TensorFlow Lite file: every 30 ms it takes three
spectra of 40 bands and gives the probability that its phrase has just been said. This module reads such a
file, computes the spectra as its training did, and runs it, so the model in ``wake_models/`` works in every
installation with no other package and nothing to download. The sound goes nowhere: it is a few seconds of
state in this object.

:class:`MicroModel` knows the operations these models use and refuses a file with any other, or one that is
damaged, with :class:`ModelError`. ``tests/test_h533_wake_words.py`` holds the result to numbers of
TensorFlow Lite's own runtime.
"""

from __future__ import annotations

import struct
from collections import deque

import numpy as np

RATE = 16_000
#: One spectrum is 30 ms of sound, a new one every 10 ms.
STEP, WINDOW, FFT, BANDS = 160, 480, 512, 40
#: What one step of a spectrum is worth to the model.
FEATURE_SCALE = 1 / 25.6
#: A file larger than this is no wake word model.
MAX_MODEL_BYTES = 4 * 1024 * 1024
MAX_TENSORS = 4096


class ModelError(ValueError):
    """The file is not a wake word model this module can run."""


# ── the spectra ──────────────────────────────────────────────────────────────────


def _bands() -> tuple[np.ndarray, np.ndarray]:
    """How much each FFT bin gives to each band: ``(bins, bands)`` for the falling and the rising side."""
    def mel(hz):
        return 1127.0 * np.log1p(np.asarray(hz) / 700.0)

    low, high = mel(125.0), mel(7500.0)
    edges = low + (high - low) / (BANDS + 1) * np.arange(BANDS + 2)
    hz = RATE / FFT
    bins = np.arange(int(1.5 + 125.0 / hz), FFT // 2 + 1)
    place = mel(bins * hz)
    bins, place = bins[place <= edges[-1]], place[place <= edges[-1]]
    side = np.maximum(np.searchsorted(edges, place, side="left"), 1)
    falls = (edges[side] - place) / (edges[side] - edges[side - 1])
    weights = np.zeros((FFT // 2 + 1, BANDS + 2))
    weights[bins, side - 1] = np.floor(falls * 4096 + 0.5)
    weights[bins, side] += np.floor((1 - falls) * 4096 + 0.5)
    return weights[:, 1:BANDS + 1], np.where(np.arange(BANDS) % 2, 0.06, 0.025)


class Spectra:
    """16-bit sound in, spectra out: the TensorFlow Lite Micro audio frontend, as microWakeWord uses it."""

    _window = np.floor((0.5 - 0.5 * np.cos(2 * np.pi / WINDOW * (np.arange(WINDOW) + 0.5))) * 4096 + 0.5)
    _weights, _smoothing = _bands()

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._rest = np.empty(0, dtype=np.int16)
        self._noise = np.zeros(BANDS)

    def feed(self, samples: np.ndarray) -> list[np.ndarray]:
        sound = np.concatenate((self._rest, samples))
        out = [self._one(sound[at:at + WINDOW]) for at in range(0, len(sound) - WINDOW + 1, STEP)]
        self._rest = sound[len(out) * STEP:]
        return out

    def _one(self, frame: np.ndarray) -> np.ndarray:
        shaped = np.floor(frame * self._window / 4096)
        # The fixed-point original scales a quiet frame up before the transform, and the result down after it.
        loudest = int(np.abs(shaped).max())
        shift = max(0, 15 - loudest.bit_length())
        spectrum = np.fft.rfft(shaped * (1 << shift), FFT) / FFT
        power = np.rint(spectrum.real) ** 2 + np.rint(spectrum.imag) ** 2
        signal = np.floor(np.floor(np.sqrt(power @ self._weights)) / (1 << shift))
        # Take the steady noise away.
        self._noise = signal * 1024 * self._smoothing + self._noise * (1 - self._smoothing)
        left = np.floor(np.maximum(signal * 0.05, signal - np.minimum(self._noise / 1024, signal)))
        # Lift what is quiet, then the logarithm.
        gain = 2.0**21 * (self._noise / 128 + 80.0) ** -0.95
        snr = np.floor(left * gain / 64)
        shrunk = np.where(snr < 8192, np.floor(snr * snr / (1 << 20)), np.floor(snr / 64) - 64)
        return np.rint(np.log(np.maximum(shrunk * 8, 1)) * 64) * FEATURE_SCALE


# ── the file ─────────────────────────────────────────────────────────────────────


class _Table:
    """A table of a FlatBuffer. Every read is inside the file, or ``struct.error`` says otherwise."""

    def __init__(self, data: bytes, at: int) -> None:
        self.data, self.at = data, at
        self.fields = at - struct.unpack_from("<i", data, at)[0]
        if not 0 <= self.fields < len(data):
            raise ModelError("damaged")
        self.count = (struct.unpack_from("<H", data, self.fields)[0] - 4) // 2

    def _field(self, number: int) -> int:
        offset = struct.unpack_from("<H", self.data, self.fields + 4 + 2 * number)[0] if number < self.count else 0
        return self.at + offset if offset else 0

    def value(self, number: int, kind: str, default=0):
        at = self._field(number)
        return struct.unpack_from("<" + kind, self.data, at)[0] if at else default

    def table(self, number: int) -> _Table | None:
        at = self._field(number)
        return _Table(self.data, at + struct.unpack_from("<I", self.data, at)[0]) if at else None

    def _vector(self, number: int) -> tuple[int, int]:
        at = self._field(number)
        if not at:
            return 0, 0
        at += struct.unpack_from("<I", self.data, at)[0]
        return at + 4, struct.unpack_from("<I", self.data, at)[0]

    def tables(self, number: int) -> list[_Table]:
        at, count = self._vector(number)
        if count > MAX_TENSORS:
            raise ModelError("damaged")
        return [_Table(self.data, at + 4 * i + struct.unpack_from("<I", self.data, at + 4 * i)[0]) for i in range(count)]

    def array(self, number: int, dtype) -> np.ndarray:
        at, count = self._vector(number)
        if at + count * np.dtype(dtype).itemsize > len(self.data):
            raise ModelError("damaged")
        return np.frombuffer(self.data, dtype=dtype, count=count, offset=at) if count else np.empty(0, dtype)


_KINDS = {2: np.dtype("<i4"), 3: np.dtype("u1"), 9: np.dtype("i1")}
# Operations of the TensorFlow Lite schema.
_CONCAT, _CONV, _DEPTHWISE, _DENSE, _SIGMOID, _RESHAPE, _SLICE, _SPLIT = 2, 3, 4, 9, 14, 22, 45, 102
_QUANTIZE, _ONCE, _VARIABLE, _READ, _ASSIGN = 114, 129, 142, 143, 144
_KNOWN = {_CONCAT, _CONV, _DEPTHWISE, _DENSE, _SIGMOID, _RESHAPE, _SLICE, _SPLIT, _QUANTIZE,
          _ONCE, _VARIABLE, _READ, _ASSIGN}


class _Tensor:
    def __init__(self, table: _Table, buffers: list[_Table]) -> None:
        self.shape = tuple(int(n) for n in table.array(0, "<i4"))
        self.kind = _KINDS.get(table.value(1, "b"))
        quantized = table.table(4)
        self.scale = quantized.array(2, "<f4").astype(np.float64) if quantized else np.empty(0)
        zero = quantized.array(3, "<i8") if quantized else np.empty(0, "<i8")
        self.zero = int(zero[0]) if zero.size else 0
        self.value: np.ndarray | None = None
        number = table.value(2, "I")
        raw = buffers[number].array(0, "u1") if number < len(buffers) else np.empty(0, "u1")
        if raw.size:
            if self.kind is None:
                raise ModelError("a kind of number it does not know")
            self.value = np.frombuffer(raw.tobytes(), dtype=self.kind).reshape(self.shape)


class MicroModel:
    """One microWakeWord model. :meth:`feed` takes spectra and answers a probability each time it has enough."""

    def __init__(self, data: bytes) -> None:
        if not isinstance(data, bytes) or data[4:8] != b"TFL3" or len(data) > MAX_MODEL_BYTES:
            raise ModelError("not a TensorFlow Lite model")
        try:
            self._load(data)
            self.reset()
            # Once, on silence: what does not fit together shows now and not at the first sound.
            self._run(np.zeros((self.stride, BANDS)))
        except ModelError:
            raise
        except (struct.error, IndexError, KeyError, ValueError, TypeError, OverflowError, AttributeError,
                ZeroDivisionError, MemoryError) as exc:
            raise ModelError(f"damaged, or not a wake word model ({type(exc).__name__})") from exc
        self.reset()

    def _load(self, data: bytes) -> None:
        root = _Table(data, struct.unpack_from("<I", data, 0)[0])
        codes = [max(code.value(0, "b"), code.value(3, "i")) for code in root.tables(1)]
        buffers = root.tables(4)
        self._graphs = []
        for graph in root.tables(2):
            tensors = [_Tensor(table, buffers) for table in graph.tables(0)]
            steps = []
            for op in graph.tables(3):
                code = codes[op.value(0, "I")]
                if code not in _KNOWN:
                    raise ModelError(f"it uses operation {code}, which wake word models do not")
                steps.append((code, op.array(1, "<i4").tolist(), op.array(2, "<i4").tolist(), op.table(4)))
            self._graphs.append((tensors, steps, graph.array(1, "<i4").tolist(), graph.array(2, "<i4").tolist()))
        tensors, _, inputs, outputs = self._graphs[0]
        if len(inputs) != 1 or len(outputs) != 1:
            raise ModelError("it takes more than one input")
        self._in, self._out = tensors[inputs[0]], tensors[outputs[0]]
        if len(self._in.shape) != 3 or self._in.shape[0] != 1 or self._in.shape[2] != BANDS or not 1 <= self._in.shape[1] <= 16:
            raise ModelError(f"it takes {self._in.shape}, not spectra of {BANDS} bands")
        if self._in.kind not in (_KINDS[3], _KINDS[9]) or self._out.kind not in (_KINDS[3], _KINDS[9]):
            raise ModelError("its numbers are not of 8 bits")
        if self._out.shape != (1, 1):
            raise ModelError("it answers more than one probability")
        self.stride = self._in.shape[1]

    def reset(self) -> None:
        """Forget every sound."""
        self._variables: dict[bytes, np.ndarray] = {}
        self._spectra: list[np.ndarray] = []
        self._started = False

    def feed(self, spectrum: np.ndarray) -> float | None:
        self._spectra.append(spectrum)
        if len(self._spectra) < self.stride:
            return None
        spectra, self._spectra = np.stack(self._spectra), []
        return self._run(spectra)

    def _run(self, spectra: np.ndarray) -> float:
        info = np.iinfo(self._in.kind)
        whole = np.clip(np.rint(spectra / self._in.scale[0] + self._in.zero), info.min, info.max)
        self._in.value = whole.astype(self._in.kind)[None]
        self._graph(0)
        return float((int(self._out.value.reshape(-1)[0]) - self._out.zero) * self._out.scale[0])

    # ── the operations ─────────────────────────────────────────────────────────────

    def _graph(self, number: int) -> None:
        tensors, steps, _, _ = self._graphs[number]
        for code, takes, gives, options in steps:
            given = [tensors[i] if i >= 0 else None for i in takes]
            if code == _ONCE:
                if not self._started:
                    self._started = True
                    other = options.value(0, "i")
                    if other == number:
                        raise ModelError("it calls itself")
                    self._graph(other)
            elif code == _VARIABLE:
                tensors[gives[0]].value = _name(options)
            elif code == _READ:
                tensors[gives[0]].value = self._variables[given[0].value]
            elif code == _ASSIGN:
                self._variables[given[0].value] = given[1].value
            elif code == _SPLIT:                 # into bands, each with its own kernel
                axis, ends = int(given[2].value), np.cumsum(given[1].value)
                if len(ends) != len(gives):
                    raise ModelError("damaged")
                for i, part in zip(gives, np.split(given[0].value, ends[:-1], axis=axis), strict=True):
                    tensors[i].value = part.reshape(tensors[i].shape)
            else:
                out = tensors[gives[0]]
                out.value = _OPERATIONS[code](out, given, options)


def _name(options: _Table) -> bytes:
    """The name of a variable: its container and its shared name."""
    return b"/".join(options.array(number, "u1").tobytes() for number in (0, 1))


def _to_scale(total: np.ndarray, factor, out: _Tensor) -> np.ndarray:
    """A sum in the scale of its output, as an 8-bit number."""
    info = np.iinfo(out.kind)
    scaled = total * factor
    return np.clip(np.floor(np.abs(scaled) + 0.5) * np.sign(scaled) + out.zero, info.min, info.max).astype(out.kind)


def _activation(value: np.ndarray, kind: int, out: _Tensor) -> np.ndarray:
    if kind == 0:
        return value
    if kind == 1:                                # ReLU: nothing below zero
        return np.maximum(value, np.array(max(out.zero, np.iinfo(out.kind).min), dtype=out.kind))
    raise ModelError("an activation it does not know")


def _patch(given: _Tensor, high: int, wide: int) -> np.ndarray:
    """The one place a kernel fits: these models remember the past themselves, so nothing slides."""
    value = given.value
    if value.ndim != 4 or value.shape[:3] != (1, high, wide):
        raise ModelError("a kernel that slides")
    return value[0].astype(np.int64) - given.zero


def _conv(out: _Tensor, given: list, options: _Table) -> np.ndarray:
    kernel = given[1].value
    patch = _patch(given[0], kernel.shape[1], kernel.shape[2]).reshape(-1)
    total = kernel.reshape(kernel.shape[0], -1).astype(np.int64) @ patch
    if given[2] is not None:
        total = total + given[2].value
    value = _to_scale(total, given[0].scale[0] * given[1].scale / out.scale[0], out)
    return _activation(value, options.value(3, "b"), out).reshape(out.shape)


def _depthwise(out: _Tensor, given: list, options: _Table) -> np.ndarray:
    kernel = given[1].value
    if options.value(3, "i", 0) != 1:
        raise ModelError("a depth it does not know")
    total = (kernel[0].astype(np.int64) * _patch(given[0], kernel.shape[1], kernel.shape[2])).sum(axis=(0, 1))
    if given[2] is not None:
        total = total + given[2].value
    value = _to_scale(total, given[0].scale[0] * given[1].scale / out.scale[0], out)
    return _activation(value, options.value(4, "b"), out).reshape(out.shape)


def _dense(out: _Tensor, given: list, options: _Table) -> np.ndarray:
    total = given[1].value.astype(np.int64) @ (given[0].value.reshape(-1).astype(np.int64) - given[0].zero)
    if len(given) > 2 and given[2] is not None:
        total = total + given[2].value
    value = _to_scale(total, given[0].scale[0] * given[1].scale / out.scale[0], out)
    return _activation(value, options.value(0, "b") if options else 0, out).reshape(out.shape)


def _sigmoid(out: _Tensor, given: list, _options) -> np.ndarray:
    real = (given[0].value.astype(np.float64) - given[0].zero) * given[0].scale[0]
    return _to_scale(1 / (1 + np.exp(-real)), 1 / out.scale[0], out)


def _quantize(out: _Tensor, given: list, _options) -> np.ndarray:
    return _to_scale(given[0].value.astype(np.int64) - given[0].zero, given[0].scale[0] / out.scale[0], out)


def _concat(out: _Tensor, given: list, options: _Table) -> np.ndarray:
    return np.concatenate([one.value for one in given], axis=options.value(0, "i"))


def _reshape(out: _Tensor, given: list, _options) -> np.ndarray:
    return given[0].value.reshape(out.shape)


def _slice(out: _Tensor, given: list, options: _Table) -> np.ndarray:
    begin, end, step = (one.value for one in given[1:4])
    from_start, to_end = options.value(0, "i"), options.value(1, "i")
    cut = tuple(slice(None if from_start >> i & 1 else int(begin[i]), None if to_end >> i & 1 else int(end[i]), int(step[i]))
                for i in range(len(begin)))
    return given[0].value[cut].reshape(out.shape)


_OPERATIONS = {_CONV: _conv, _DEPTHWISE: _depthwise, _DENSE: _dense, _SIGMOID: _sigmoid, _QUANTIZE: _quantize,
               _CONCAT: _concat, _RESHAPE: _reshape, _SLICE: _slice}


class MicroEar:
    """Models that listen to one stream of sound. A phrase is heard when its probability, averaged over the
    last *window* answers, passes its *cutoff*; then the ear forgets, so one phrase is heard once."""

    def __init__(self, models: dict[str, tuple[bytes, float, int]]) -> None:
        self._models = {name: (MicroModel(data), cutoff, deque(maxlen=window)) for name, (data, cutoff, window) in models.items()}
        self._spectra = Spectra()
        #: Spectra until an answer counts: right after a start the network has heard only made-up silence.
        self._deaf = 0
        self.reset()

    def reset(self) -> None:
        self._spectra.reset()
        self._deaf = 25
        for model, _, last in self._models.values():
            model.reset()
            last.clear()

    def feed(self, samples: np.ndarray) -> dict[str, float]:
        """The phrases heard in *samples* (16-bit, one channel, 16 kHz), with how sure it is."""
        heard: dict[str, float] = {}
        for spectrum in self._spectra.feed(samples):
            self._deaf = max(0, self._deaf - 1)
            for name, (model, cutoff, last) in self._models.items():
                sure = model.feed(spectrum)
                if sure is None or self._deaf:
                    continue
                last.append(sure)
                if len(last) == last.maxlen and (mean := sum(last) / len(last)) > cutoff:
                    heard[name] = max(mean, heard.get(name, 0.0))
        if heard:
            self.reset()
        return heard
