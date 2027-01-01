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

# --- v3: keep the AutoMix EQ node permanently attached ---
# Root cause of the mid-transition stutter (~20-30% progress):
# the bass swap starts at progress 0.24; when the outgoing EQ gain
# crosses the 0.05 "active" threshold (~progress 0.26), setGains
# reports a topology change and syncEffectGraph() rebuilds the
# outgoing player's node graph. replaceEffectNodes() pauses the
# engine, stops the output hardware, detaches/reattaches nodes and
# resumes -- an audible restart of the still-dominant outgoing song.
# The same restart hits the incoming deck at ~progress 0.74 when its
# EQ disengages. Fix: attach the EQ node from load (flat = inaudible)
# and never change topology afterwards; only band gains move.
deck = pathlib.Path(
    "Sources/Coda/Core/Player/Streaming/AudioPlaybackDeck.swift"
)
d = deck.read_text()

old_load = """        autoMixEqualizer.resetGains()
        let initialNodes = chain.streamingNodes(for: studioConfig)"""
new_load = """        autoMixEqualizer.resetGains()
        var initialNodes = chain.streamingNodes(for: studioConfig)
        if let eqNode = autoMixEqualizer.activeNode {
            initialNodes.append(eqNode)
        }"""
assert old_load in d, "load pattern not found"
d = d.replace(old_load, new_load)

old_active = """    var activeNode: AVAudioUnitEQ? {
        let isActive = abs(gains.low) >= 0.05 || abs(gains.mid) >= 0.05 || abs(gains.high) >= 0.05
        guard isActive else { return nil }
        return ensureEqualizer()
    }"""
new_active = """    var activeNode: AVAudioUnitEQ? {
        // Always attached (flat gains are inaudible) so engaging or
        // disengaging the hand-over EQ never rebuilds the node graph
        // mid-transition, which restarted the engine audibly.
        ensureEqualizer()
    }"""
assert old_active in d, "activeNode pattern not found"
d = d.replace(old_active, new_active)

old_set = """    func setGains(low: Float, mid: Float, high: Float) -> Bool {
        let wasActive = abs(gains.low) >= 0.05 || abs(gains.mid) >= 0.05 || abs(gains.high) >= 0.05
        gains = (low, mid, high)
        let isActive = abs(low) >= 0.05 || abs(mid) >= 0.05 || abs(high) >= 0.05
        if isActive {
            let eq = ensureEqualizer()
            for (band, gain) in zip(eq.bands, [low, mid, high]) { band.gain = gain }
        }
        return wasActive != isActive
    }"""
new_set = """    func setGains(low: Float, mid: Float, high: Float) -> Bool {
        gains = (low, mid, high)
        let eq = ensureEqualizer()
        for (band, gain) in zip(eq.bands, [low, mid, high]) { band.gain = gain }
        // Topology never changes: the node is always attached.
        return false
    }"""
assert old_set in d, "setGains pattern not found"
d = d.replace(old_set, new_set)

deck.write_text(d)
print("patched v3: AutoMix EQ permanently attached")
