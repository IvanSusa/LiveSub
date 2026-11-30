import Accelerate
import Foundation

public struct SpeakerAssignment: Equatable, Sendable {
    public let speakerID: String
    public let defaultName: String
    public let colorIndex: Int
    public let isNewSpeaker: Bool
    public let didSwitchSpeaker: Bool

    public init(
        speakerID: String,
        defaultName: String,
        colorIndex: Int,
        isNewSpeaker: Bool,
        didSwitchSpeaker: Bool
    ) {
        self.speakerID = speakerID
        self.defaultName = defaultName
        self.colorIndex = colorIndex
        self.isNewSpeaker = isNewSpeaker
        self.didSwitchSpeaker = didSwitchSpeaker
    }
}

/// Real-time on-device acoustic voiceprint clusterer using Apple Accelerate (vDSP).
/// Extracts voiced-frame 12-dim liftered MFCCs + autocorrelation pitch (F0) + spectral brightness
/// to distinguish remote meeting speakers ("对方 1", "对方 2", ...) with < 1 ms latency and zero API cost.
public final class RemoteSpeakerDiarizer: @unchecked Sendable {
    private struct SpeakerCluster {
        let id: String
        let index: Int
        var centroid: [Float]
        var updates: Int
    }

    private let lock = NSLock()
    private let sampleRate: Float = 16_000
    private let fftSize = 512
    private let hopSize = 256
    private let melBands = 26
    private let mfccCount = 12
    private let maxSpeakers: Int

    private var similarityThreshold: Float
    private let hannWindow: [Float]
    private let melFilterbank: [[Float]]
    private let dctMatrix: [[Float]]
    private let lifterWeights: [Float]
    private let fftSetup: vDSP.FFT<DSPSplitComplex>

    private var clusters: [SpeakerCluster] = []
    private var currentSpeakerID: String?
    private var currentTurnFrames: [[Float]] = []
    private var recentWindowFrames: [[Float]] = []
    private var silentChunkStreak = 0
    private var lastAssignedOnThisTurn = false
    private var pcmCarry: [Float] = []

    public init(maxSpeakers: Int = 6, similarityThreshold: Double = 0.84) {
        self.maxSpeakers = max(2, min(8, maxSpeakers))
        self.similarityThreshold = Float(max(0.65, min(0.96, similarityThreshold)))

        self.hannWindow = vDSP.window(
            ofType: Float.self,
            usingSequence: .hanningDenormalized,
            count: 512,
            isHalfWindow: false
        )
        self.melFilterbank = Self.buildMelFilterbank(
            sampleRate: 16_000,
            fftSize: 512,
            numBands: 26,
            lowFreq: 120,
            highFreq: 7_600
        )
        self.dctMatrix = Self.buildDCTMatrix(numBands: 26, numCoeffs: 12)
        // Mild cepstral liftering to keep c1..c12 O(1) without letting one coefficient dominate cosine similarity
        self.lifterWeights = (1...12).map { k in
            (1.0 + 3.0 * sin(Float.pi * Float(k) / 14.0)) / 4.0
        }
        self.fftSetup = vDSP.FFT(log2n: 9, radix: .radix2, ofType: DSPSplitComplex.self)!
    }

    public func updateSensitivity(_ threshold: Double) {
        lock.withLock {
            self.similarityThreshold = Float(max(0.65, min(0.96, threshold)))
        }
    }

    public func reset() {
        lock.withLock {
            clusters.removeAll()
            currentSpeakerID = nil
            currentTurnFrames.removeAll()
            recentWindowFrames.removeAll()
            silentChunkStreak = 0
            lastAssignedOnThisTurn = false
            pcmCarry.removeAll()
        }
    }

    public func notifySilenceChunk() {
        lock.withLock {
            silentChunkStreak += 1
            if silentChunkStreak >= 5 {
                // >= 500 ms pause indicates a turn boundary for acoustic clustering
                currentTurnFrames.removeAll(keepingCapacity: true)
                recentWindowFrames.removeAll(keepingCapacity: true)
                lastAssignedOnThisTurn = false
                pcmCarry.removeAll(keepingCapacity: true)
            }
        }
    }

    /// Processes a 16 kHz Int16 mono PCM audio chunk and returns the latest speaker assignment
    /// once enough voiced speech (~200 ms) has been observed for reliable matching.
    public func processAudioChunk(_ pcm16kMono: Data) -> SpeakerAssignment? {
        let sampleCount = pcm16kMono.count / MemoryLayout<Int16>.size
        guard sampleCount > 0 else { return nil }

        var floatSamples = [Float](repeating: 0, count: sampleCount)
        pcm16kMono.withUnsafeBytes { raw in
            let int16Ptr = raw.bindMemory(to: Int16.self)
            let invScale: Float = 1.0 / Float(Int16.max)
            for i in 0..<sampleCount {
                floatSamples[i] = Float(int16Ptr[i]) * invScale
            }
        }

        return lock.withLock {
            processFloatSamplesLocked(floatSamples)
        }
    }

    // MARK: - Internal DSP & Clustering

    private func processFloatSamplesLocked(_ samples: [Float]) -> SpeakerAssignment? {
        // Compute chunk RMS to skip pure silence chunks
        let rms = vDSP.rootMeanSquare(samples)
        if rms < 0.010 {
            silentChunkStreak += 1
            if silentChunkStreak >= 5 {
                currentTurnFrames.removeAll(keepingCapacity: true)
                recentWindowFrames.removeAll(keepingCapacity: true)
                lastAssignedOnThisTurn = false
                pcmCarry.removeAll(keepingCapacity: true)
            }
            return nil
        }

        silentChunkStreak = 0
        pcmCarry.append(contentsOf: samples)

        var extractedNewFrames = 0
        while pcmCarry.count >= fftSize {
            let frame = Array(pcmCarry.prefix(fftSize))
            pcmCarry.removeFirst(hopSize)

            if let feature = extractVoicedFrameFeature(frame) {
                currentTurnFrames.append(feature)
                recentWindowFrames.append(feature)
                extractedNewFrames += 1

                if currentTurnFrames.count > 180 {
                    currentTurnFrames.removeFirst(currentTurnFrames.count - 180)
                }
                if recentWindowFrames.count > 65 {
                    recentWindowFrames.removeFirst(recentWindowFrames.count - 65)
                }
            }
        }

        guard extractedNewFrames > 0 else { return nil }

        // Need ~12 voiced frames (~200-300 ms of voiced speech) before first turn assignment
        if !lastAssignedOnThisTurn {
            guard currentTurnFrames.count >= 12 else { return nil }
            lastAssignedOnThisTurn = true
            let embedding = aggregateEmbedding(frames: currentTurnFrames)
            return assignSpeakerLocked(embedding: embedding, isMidTurnCheck: false)
        }

        // Refine assignment after accumulating ~35 voiced frames (~0.7s) or check for rapid
        // back-to-back speaker change every 45 voiced frames (~1.0s)
        if currentTurnFrames.count == 35 {
            let embedding = aggregateEmbedding(frames: currentTurnFrames)
            return assignSpeakerLocked(embedding: embedding, isMidTurnCheck: false)
        }

        if recentWindowFrames.count >= 55 && currentTurnFrames.count % 45 == 0 {
            let windowEmbedding = aggregateEmbedding(frames: recentWindowFrames)
            return assignSpeakerLocked(embedding: windowEmbedding, isMidTurnCheck: true)
        }

        return nil
    }

    private func assignSpeakerLocked(embedding: [Float], isMidTurnCheck: Bool) -> SpeakerAssignment {
        if clusters.isEmpty {
            let first = SpeakerCluster(id: "remote-1", index: 1, centroid: embedding, updates: 1)
            clusters.append(first)
            let prev = currentSpeakerID
            currentSpeakerID = first.id
            return SpeakerAssignment(
                speakerID: first.id,
                defaultName: "对方 1",
                colorIndex: 0,
                isNewSpeaker: true,
                didSwitchSpeaker: prev != nil && prev != first.id
            )
        }

        var bestIndex = 0
        var bestSim: Float = -1.0
        var currentSim: Float = -1.0

        for (idx, cluster) in clusters.enumerated() {
            let sim = cosineSimilarity(embedding, cluster.centroid)
            if sim > bestSim {
                bestSim = sim
                bestIndex = idx
            }
            if cluster.id == currentSpeakerID {
                currentSim = sim
            }
        }

        // During mid-turn sliding checks, require a clear margin over the active speaker to avoid flicker.
        if isMidTurnCheck, let activeID = currentSpeakerID {
            let bestCluster = clusters[bestIndex]
            if bestCluster.id == activeID {
                if bestSim >= similarityThreshold {
                    updateCentroidLocked(at: bestIndex, with: embedding)
                }
                return SpeakerAssignment(
                    speakerID: activeID,
                    defaultName: "对方 \(bestCluster.index)",
                    colorIndex: (bestCluster.index - 1) % 6,
                    isNewSpeaker: false,
                    didSwitchSpeaker: false
                )
            }
            // Only switch mid-turn if clearly closer to another speaker or completely dissimilar to current
            let clearlyAnotherKnown = (bestSim >= similarityThreshold && (bestSim - currentSim) >= 0.08)
            let clearlyBrandNew = (bestSim < similarityThreshold - 0.08 && currentSim < similarityThreshold - 0.10 && clusters.count < maxSpeakers)
            if !clearlyAnotherKnown && !clearlyBrandNew {
                if let activeIdx = clusters.firstIndex(where: { $0.id == activeID }) {
                    return SpeakerAssignment(
                        speakerID: activeID,
                        defaultName: "对方 \(clusters[activeIdx].index)",
                        colorIndex: (clusters[activeIdx].index - 1) % 6,
                        isNewSpeaker: false,
                        didSwitchSpeaker: false
                    )
                }
            }
        }

        let prevSpeaker = currentSpeakerID
        if bestSim >= similarityThreshold || clusters.count >= maxSpeakers {
            updateCentroidLocked(at: bestIndex, with: embedding)
            let matched = clusters[bestIndex]
            currentSpeakerID = matched.id
            return SpeakerAssignment(
                speakerID: matched.id,
                defaultName: "对方 \(matched.index)",
                colorIndex: (matched.index - 1) % 6,
                isNewSpeaker: false,
                didSwitchSpeaker: prevSpeaker != nil && prevSpeaker != matched.id
            )
        } else {
            let nextNumber = clusters.count + 1
            let newCluster = SpeakerCluster(
                id: "remote-\(nextNumber)",
                index: nextNumber,
                centroid: embedding,
                updates: 1
            )
            clusters.append(newCluster)
            currentSpeakerID = newCluster.id
            return SpeakerAssignment(
                speakerID: newCluster.id,
                defaultName: "对方 \(nextNumber)",
                colorIndex: (nextNumber - 1) % 6,
                isNewSpeaker: true,
                didSwitchSpeaker: prevSpeaker != nil && prevSpeaker != newCluster.id
            )
        }
    }

    private func updateCentroidLocked(at index: Int, with embedding: [Float]) {
        let count = clusters[index].updates
        let alpha: Float = max(0.08, min(0.28, 1.0 / Float(count + 2)))
        var updated = [Float](repeating: 0, count: embedding.count)
        for i in 0..<embedding.count {
            updated[i] = (1.0 - alpha) * clusters[index].centroid[i] + alpha * embedding[i]
        }
        clusters[index].centroid = l2Normalize(updated)
        clusters[index].updates += 1
    }

    /// Extracts a 14-dimensional feature vector from a 512-sample (32 ms) frame:
    /// [12 liftered MFCCs, spectral centroid, pitch log-F0] — returns nil for unvoiced/silent frames.
    private func extractVoicedFrameFeature(_ frame: [Float]) -> [Float]? {
        let frameRMS = vDSP.rootMeanSquare(frame)
        guard frameRMS > 0.015 else { return nil }

        // Estimate fundamental pitch (F0) via normalized autocorrelation in [75 Hz, 380 Hz]
        // At 16 kHz: lag 42 (~381 Hz) ... lag 213 (~75 Hz)
        guard let pitchNorm = estimatePitchLogF0(frame: frame) else {
            // Require voiced periodicity to skip unvoiced consonants/clicks/keyboard noise
            return nil
        }

        // Pre-emphasis: y[n] = x[n] - 0.97 * x[n-1]
        var preEmph = [Float](repeating: 0, count: fftSize)
        preEmph[0] = frame[0]
        for i in 1..<fftSize {
            preEmph[i] = frame[i] - 0.97 * frame[i - 1]
        }

        // Hann window
        var windowed = [Float](repeating: 0, count: fftSize)
        vDSP.multiply(preEmph, hannWindow, result: &windowed)

        // Real FFT -> Power spectrum (256 bins)
        let halfN = fftSize / 2
        var realIn = [Float](repeating: 0, count: halfN)
        var imagIn = [Float](repeating: 0, count: halfN)
        var realOut = [Float](repeating: 0, count: halfN)
        var imagOut = [Float](repeating: 0, count: halfN)

        for i in 0..<halfN {
            realIn[i] = windowed[2 * i]
            imagIn[i] = windowed[2 * i + 1]
        }

        var powerSpectrum = [Float](repeating: 0, count: halfN)
        realIn.withUnsafeMutableBufferPointer { rIn in
            imagIn.withUnsafeMutableBufferPointer { iIn in
                realOut.withUnsafeMutableBufferPointer { rOut in
                    imagOut.withUnsafeMutableBufferPointer { iOut in
                        let splitIn = DSPSplitComplex(realp: rIn.baseAddress!, imagp: iIn.baseAddress!)
                        var splitOut = DSPSplitComplex(realp: rOut.baseAddress!, imagp: iOut.baseAddress!)
                        fftSetup.forward(input: splitIn, output: &splitOut)
                        for k in 0..<halfN {
                            let re = rOut[k]
                            let im = iOut[k]
                            powerSpectrum[k] = (re * re + im * im) / Float(fftSize)
                        }
                    }
                }
            }
        }

        // Spectral centroid (normalized 0...1 over Nyquist)
        var weightedFreqSum: Float = 0
        var powerSum: Float = 1e-9
        let binHz = sampleRate / Float(fftSize)
        for k in 1..<halfN {
            let p = powerSpectrum[k]
            weightedFreqSum += Float(k) * binHz * p
            powerSum += p
        }
        let centroidNorm = (weightedFreqSum / powerSum) / (sampleRate * 0.5)

        // Mel filterbank log energies
        var logMel = [Float](repeating: 0, count: melBands)
        for b in 0..<melBands {
            var energy: Float = 0
            let weights = melFilterbank[b]
            vDSP_dotpr(powerSpectrum, 1, weights, 1, &energy, vDSP_Length(halfN))
            logMel[b] = log(max(energy, 1e-9))
        }

        // DCT-II -> 12 MFCCs (excluding c0 energy for volume invariance) + balanced liftering
        var features = [Float](repeating: 0, count: mfccCount + 2)
        for c in 0..<mfccCount {
            var val: Float = 0
            vDSP_dotpr(logMel, 1, dctMatrix[c], 1, &val, vDSP_Length(melBands))
            features[c] = (val * lifterWeights[c]) * 0.35
        }
        // Center centroid around typical mid-speech brightness (~0.20) so male/female/bright voices diverge cleanly
        features[mfccCount] = (centroidNorm - 0.20) * 5.0
        // Balanced pitch weight (log2(F0/160): -1.0 @ 80Hz, 0 @ 160Hz, +1.0 @ 320Hz)
        features[mfccCount + 1] = pitchNorm * 3.8

        return features
    }

    private func estimatePitchLogF0(frame: [Float]) -> Float? {
        let n = frame.count
        var mean: Float = 0
        vDSP_meanv(frame, 1, &mean, vDSP_Length(n))

        var centered = [Float](repeating: 0, count: n)
        var negMean = -mean
        vDSP_vsadd(frame, 1, &negMean, &centered, 1, vDSP_Length(n))

        var zeroLag: Float = 0
        vDSP_dotpr(centered, 1, centered, 1, &zeroLag, vDSP_Length(n))
        guard zeroLag > 1e-6 else { return nil }

        let minLag = 42   // ~381 Hz
        let maxLag = 213  // ~75 Hz
        let lagCount = maxLag - minLag + 1
        var corrs = [Float](repeating: 0, count: lagCount)
        var globalMaxCorr: Float = -1.0

        centered.withUnsafeBufferPointer { ptr in
            guard let base = ptr.baseAddress else { return }
            for idx in 0..<lagCount {
                let lag = minLag + idx
                let len = n - lag
                var dot: Float = 0
                vDSP_dotpr(base, 1, base + lag, 1, &dot, vDSP_Length(len))
                var norm1: Float = 0
                var norm2: Float = 0
                vDSP_dotpr(base, 1, base, 1, &norm1, vDSP_Length(len))
                vDSP_dotpr(base + lag, 1, base + lag, 1, &norm2, vDSP_Length(len))
                let denom = sqrt(max(norm1 * norm2, 1e-9))
                let corr = dot / denom
                corrs[idx] = corr
                if corr > globalMaxCorr {
                    globalMaxCorr = corr
                }
            }
        }

        // Voiced speech typically has strong autocorrelation >= 0.36
        guard globalMaxCorr >= 0.36 else { return nil }

        // Octave-safe fundamental selection (McLeod/YIN principle):
        // choose the FIRST local maximum (shortest lag = true fundamental F0, not 2x/3x subharmonic)
        // whose correlation reaches >= 88% of globalMaxCorr.
        let peakThreshold = max(0.36, globalMaxCorr * 0.88)
        var selectedLag = minLag
        var foundPeak = false
        for idx in 1..<(lagCount - 1) {
            let v = corrs[idx]
            if v >= peakThreshold && v >= corrs[idx - 1] && v >= corrs[idx + 1] {
                selectedLag = minLag + idx
                foundPeak = true
                break
            }
        }
        if !foundPeak {
            if let bestIdx = corrs.indices.max(by: { corrs[$0] < corrs[$1] }) {
                selectedLag = minLag + bestIdx
            }
        }

        let f0 = sampleRate / Float(selectedLag)
        return log2(f0 / 160.0)
    }

    private func aggregateEmbedding(frames: [[Float]]) -> [Float] {
        let dim = mfccCount + 2
        let count = Float(max(1, frames.count))

        var mean = [Float](repeating: 0, count: dim)
        for f in frames {
            for i in 0..<dim { mean[i] += f[i] }
        }
        for i in 0..<dim { mean[i] /= count }

        var variance = [Float](repeating: 0, count: mfccCount)
        for f in frames {
            for i in 0..<mfccCount {
                let d = f[i] - mean[i]
                variance[i] += d * d
            }
        }

        var combined = [Float](repeating: 0, count: dim + mfccCount)
        for i in 0..<dim {
            combined[i] = mean[i]
        }
        for i in 0..<mfccCount {
            combined[dim + i] = sqrt(variance[i] / count) * 0.35
        }
        return l2Normalize(combined)
    }

    private func l2Normalize(_ v: [Float]) -> [Float] {
        var normSq: Float = 0
        vDSP_dotpr(v, 1, v, 1, &normSq, vDSP_Length(v.count))
        let norm = sqrt(max(normSq, 1e-9))
        var out = [Float](repeating: 0, count: v.count)
        var inv = 1.0 / norm
        vDSP_vsmul(v, 1, &inv, &out, 1, vDSP_Length(v.count))
        return out
    }

    private func cosineSimilarity(_ a: [Float], _ b: [Float]) -> Float {
        guard a.count == b.count, !a.isEmpty else { return 0 }
        var dot: Float = 0
        vDSP_dotpr(a, 1, b, 1, &dot, vDSP_Length(a.count))
        return dot
    }

    private static func hzToMel(_ hz: Float) -> Float {
        2595.0 * log10(1.0 + hz / 700.0)
    }

    private static func melToHz(_ mel: Float) -> Float {
        700.0 * (pow(10.0, mel / 2595.0) - 1.0)
    }

    private static func buildMelFilterbank(
        sampleRate: Float,
        fftSize: Int,
        numBands: Int,
        lowFreq: Float,
        highFreq: Float
    ) -> [[Float]] {
        let halfN = fftSize / 2
        let lowMel = hzToMel(lowFreq)
        let highMel = hzToMel(highFreq)

        let melPoints = (0...(numBands + 1)).map { i in
            lowMel + Float(i) * (highMel - lowMel) / Float(numBands + 1)
        }
        let bins = melPoints.map { mel -> Int in
            let hz = melToHz(mel)
            return max(0, min(halfN - 1, Int(floor((Float(fftSize) + 1.0) * hz / sampleRate))))
        }

        var bank = [[Float]](repeating: [Float](repeating: 0, count: halfN), count: numBands)
        for m in 1...numBands {
            let left = bins[m - 1]
            let center = max(left + 1, bins[m])
            let right = max(center + 1, min(halfN - 1, bins[m + 1]))

            for k in left..<center where k < halfN {
                bank[m - 1][k] = Float(k - left) / Float(max(1, center - left))
            }
            for k in center...right where k < halfN {
                bank[m - 1][k] = Float(right - k) / Float(max(1, right - center))
            }
        }
        return bank
    }

    private static func buildDCTMatrix(numBands: Int, numCoeffs: Int) -> [[Float]] {
        // Coefficients c1...c{numCoeffs} (skipping c0 energy)
        var matrix: [[Float]] = []
        let scale = sqrt(2.0 / Float(numBands))
        for k in 1...numCoeffs {
            var row = [Float](repeating: 0, count: numBands)
            for n in 0..<numBands {
                row[n] = scale * cos(Float.pi * Float(k) * (Float(n) + 0.5) / Float(numBands))
            }
            matrix.append(row)
        }
        return matrix
    }
}
