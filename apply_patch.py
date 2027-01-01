#!/usr/bin/env python3
"""Coda AutoMix stutter fix v2.

Diagnosis so far: the fade envelope already lands outgoing gain 0 /
incoming gain 1 / incoming rate 1.0 / incoming EQ flat at progress 1,
so the audible stutter at hand-over completion is not a gain/rate jump.
The heavy work in finish() is decks[outgoing].clear(), which stops the
outgoing deck's AVAudioEngine and its output hardware
(AudioPlayer.stop -> stopEngine -> outputUnit.stopHardware) on the main
actor, in the same frame the incoming song takes over at full volume.

v1 delayed that clear by 300ms; the stutter stayed or moved with it
(could not tell apart at 300ms). v2 delays the outgoing clear (and the
EQ reset) by 3 seconds, leaving the outgoing deck playing muted
(deckGains[outgoing] = 0) in the meantime. If the stutter moves to
~3s after the transition ends, clear()/stopHardware is the culprit and
the permanent fix is a gentle/lazy teardown. If it stays at the
transition end, the culprit is in the finish frame itself
(completed callback / UI / rate setter).

Safety: the delayed clear only runs if no new transition or
preparation has started and the outgoing deck still holds the same
item; otherwise prepare()/cancel() already cleared or reused it.
"""
import pathlib
import sys

p = pathlib.Path(
    "Sources/Coda/Core/Player/AutoMix/AutoMixDeckTransitionController.swift"
)
s = p.read_text()

old = """        envelopeTask?.cancel()
        envelopeTask = nil
        decks[
            transition.outgoingDeckIndex
        ].clear()
        activeDeckIndex =
            transition.incomingDeckIndex
        resetAutoMixEqualizers()
        activeDeck.rate =
            wantsPlayback ? 1 : 0
        deckGains = activeDeckIndex == 0
            ? [1, 0]
            : [0, 1]
        activeTransition = nil
        applyOutputVolumes()"""

new = """        envelopeTask?.cancel()
        envelopeTask = nil
        activeDeckIndex =
            transition.incomingDeckIndex
        // Defer tearing down the outgoing deck: clear() stops its
        // audio engine and output hardware, which is audible as a
        // stutter in the incoming song when done in this frame.
        // The outgoing deck keeps playing muted (gain 0 below)
        // until the delayed clear runs.
        let outgoingIndex =
            transition.outgoingDeckIndex
        let outgoingItemID =
            decks[outgoingIndex].itemID
        resetAutoMixEqualizers()
        activeDeck.rate =
            wantsPlayback ? 1 : 0
        deckGains = activeDeckIndex == 0
            ? [1, 0]
            : [0, 1]
        activeTransition = nil
        applyOutputVolumes()
        envelopeTask = Task { @MainActor [weak self] in
            try? await Task.sleep(for: .seconds(3))
            guard let self,
                  !Task.isCancelled,
                  self.activeTransition == nil,
                  self.preparedTransition == nil,
                  let outgoingItemID,
                  self.decks[outgoingIndex].itemID
                      == outgoingItemID else {
                return
            }
            self.decks[outgoingIndex].clear()
        }"""

assert old in s, "pattern not found"
assert s.count(old) == 1, "pattern not unique"
p.write_text(s.replace(old, new))
print("patched v2: outgoing clear deferred 3s")
