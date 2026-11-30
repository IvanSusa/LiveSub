import AppKit
import LiveSubCore
import Observation
import SwiftUI
import UniformTypeIdentifiers

@MainActor
@Observable
final class TranscriptViewState {
    enum SpeakerFilter: String, CaseIterable, Identifiable {
        case all = "全部"
        case remote = "对方"
        case local = "我"
        var id: String { rawValue }
    }

    var searchText: String = ""
    var speakerFilter: SpeakerFilter = .all
    var showClearConfirm = false
    var toastMessage: String?
    var renamingSpeakerID: String?
    var renameDraft: String = ""
}

struct TranscriptWindowView: View {
    @Bindable var coordinator: MeetingTranslatorCoordinator
    @Bindable var uiState: TranscriptViewState

    private var filteredSegments: [SubtitleSegment] {
        coordinator.allSegments.filter { seg in
            switch uiState.speakerFilter {
            case .all: break
            case .remote: if seg.speaker != .remote { return false }
            case .local: if seg.speaker != .local { return false }
            }
            let query = uiState.searchText.trimmingCharacters(in: .whitespacesAndNewlines)
            if query.isEmpty { return true }
            return seg.translatedText.localizedCaseInsensitiveContains(query) ||
                seg.originalText.localizedCaseInsensitiveContains(query)
        }
    }

    var body: some View {
        VStack(spacing: 0) {
            toolbarHeader
                .padding(14)
                .background(Color(nsColor: .windowBackgroundColor))

            Divider()

            if filteredSegments.isEmpty {
                ContentUnavailableView(
                    coordinator.allSegments.isEmpty ? "暂无会议记录" : "未找到匹配的对话",
                    systemImage: "captions.bubble",
                    description: Text(
                        coordinator.allSegments.isEmpty
                            ? "开始同传后，对方与你的双语字幕会自动按时间沉淀在这里，方便检索与导出。"
                            : "试试换一个关键词或切换发言人筛选。"
                    )
                )
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ScrollViewReader { proxy in
                    ScrollView {
                        LazyVStack(alignment: .leading, spacing: 12) {
                            ForEach(filteredSegments) { seg in
                                transcriptCard(seg)
                                    .id(seg.id)
                            }
                        }
                        .padding(16)
                    }
                    .onChange(of: filteredSegments.last?.id) { _, newID in
                        if uiState.searchText.isEmpty, let newID {
                            proxy.scrollTo(newID, anchor: .bottom)
                        }
                    }
                }
            }
        }
        .overlay(alignment: .bottom) {
            if let toast = uiState.toastMessage {
                Text(toast)
                    .font(.system(size: 12, weight: .medium))
                    .padding(.horizontal, 14)
                    .padding(.vertical, 8)
                    .background(.ultraThinMaterial)
                    .clipShape(Capsule())
                    .shadow(radius: 6)
                    .padding(.bottom, 16)
                    .transition(.opacity)
            }
        }
        .confirmationDialog("清空当前会议记录？", isPresented: $uiState.showClearConfirm) {
            Button("清空全部记录", role: .destructive) {
                coordinator.clearTranscript()
                showToast("已清空会议记录")
            }
            Button("取消", role: .cancel) {}
        } message: {
            Text("清空后无法恢复，建议先导出 Markdown 备份。")
        }
        .frame(minWidth: 640, minHeight: 460)
    }

    private var toolbarHeader: some View {
        VStack(spacing: 10) {
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text("会议双语记录")
                        .font(.headline)
                    Text("\(coordinator.overallStatusLabel) · 共 \(coordinator.allSegments.count) 条 · \(coordinator.formattedDuration)")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }

                Spacer()

                Button {
                    coordinator.toggleSession()
                } label: {
                    Label(
                        coordinator.isSessionRunning ? "停止同传" : "开始同传",
                        systemImage: coordinator.isSessionRunning ? "stop.fill" : "play.fill"
                    )
                }
                .buttonStyle(.borderedProminent)
                .tint(coordinator.isSessionRunning ? .red : .accentColor)

                Button {
                    coordinator.copyAllTranscript()
                    showToast("已复制 Markdown 到剪贴板")
                } label: {
                    Label("复制", systemImage: "doc.on.doc")
                }
                .disabled(coordinator.allSegments.isEmpty)

                Menu {
                    Button("导出 Markdown (.md)") { exportFile(ext: "md", content: coordinator.exportMarkdown()) }
                    Button("导出纯文本 (.txt)") { exportFile(ext: "txt", content: coordinator.exportPlainText()) }
                    Button("导出双语字幕 (.srt)") { exportFile(ext: "srt", content: coordinator.exportSRT()) }
                } label: {
                    Label("导出", systemImage: "square.and.arrow.up")
                }
                .disabled(coordinator.allSegments.isEmpty)

                Button(role: .destructive) {
                    uiState.showClearConfirm = true
                } label: {
                    Image(systemName: "trash")
                }
                .disabled(coordinator.allSegments.isEmpty)
                .help("清空记录")
            }

            HStack(spacing: 10) {
                HStack(spacing: 6) {
                    Image(systemName: "magnifyingglass")
                        .foregroundStyle(.secondary)
                    TextField("搜索原文或译文关键词…", text: $uiState.searchText)
                        .textFieldStyle(.plain)
                    if !uiState.searchText.isEmpty {
                        Button {
                            uiState.searchText = ""
                        } label: {
                            Image(systemName: "xmark.circle.fill")
                                .foregroundStyle(.secondary)
                        }
                        .buttonStyle(.plain)
                    }
                }
                .padding(.horizontal, 10)
                .padding(.vertical, 6)
                .background(Color(nsColor: .controlBackgroundColor))
                .clipShape(RoundedRectangle(cornerRadius: 8))

                Picker("发言人", selection: $uiState.speakerFilter) {
                    ForEach(TranscriptViewState.SpeakerFilter.allCases) { f in
                        Text(f.rawValue).tag(f)
                    }
                }
                .pickerStyle(.segmented)
                .frame(width: 180)
            }
        }
    }

    private func transcriptCard(_ seg: SubtitleSegment) -> some View {
        let accent: Color = SpeakerPalette.color(for: seg)

        return VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 8) {
                Button {
                    uiState.renameDraft = seg.speakerLabel
                    uiState.renamingSpeakerID = seg.speakerID
                } label: {
                    Label(seg.speakerLabel, systemImage: seg.speaker.systemImage)
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(accent)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 3)
                        .background(accent.opacity(0.14))
                        .clipShape(Capsule())
                }
                .buttonStyle(.plain)
                .help("点击修改这位发言人的显示名称（将同步更新该声纹的全部记录）")
                .popover(
                    isPresented: Binding(
                        get: { uiState.renamingSpeakerID == seg.speakerID },
                        set: { if !$0 { uiState.renamingSpeakerID = nil } }
                    )
                ) {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("重命名发言人")
                            .font(.headline)
                        TextField("例如：Alex / 产品经理 / 客户", text: $uiState.renameDraft)
                            .textFieldStyle(.roundedBorder)
                            .frame(width: 200)
                            .onSubmit {
                                coordinator.renameSpeaker(speakerID: seg.speakerID, to: uiState.renameDraft)
                                uiState.renamingSpeakerID = nil
                                showToast("已更新发言人名称")
                            }
                        HStack {
                            Spacer()
                            Button("取消") { uiState.renamingSpeakerID = nil }
                            Button("保存") {
                                coordinator.renameSpeaker(speakerID: seg.speakerID, to: uiState.renameDraft)
                                uiState.renamingSpeakerID = nil
                                showToast("已更新发言人名称")
                            }
                            .buttonStyle(.borderedProminent)
                        }
                    }
                    .padding(12)
                }

                Text(seg.timestamp, format: .dateTime.hour().minute().second())
                    .font(.caption.monospacedDigit())
                    .foregroundStyle(.secondary)

                if let src = seg.sourceLanguageCode, !src.isEmpty {
                    Text("\(src) → \(seg.targetLanguageCode)")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 2)
                        .background(Color.secondary.opacity(0.12))
                        .clipShape(Capsule())
                }

                if !seg.isFinal {
                    Text("实时更新中")
                        .font(.caption2)
                        .foregroundStyle(.orange)
                }

                Spacer()

                Button {
                    let body = [seg.translatedText, seg.originalText]
                        .filter { !$0.isEmpty }
                        .joined(separator: "\n")
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(body, forType: .string)
                    showToast("已复制该条对话")
                } label: {
                    Image(systemName: "doc.on.doc")
                        .font(.caption)
                }
                .buttonStyle(.plain)
                .foregroundStyle(.secondary)
            }

            if !seg.translatedText.isEmpty {
                Text(seg.translatedText)
                    .font(.system(size: 15, weight: .medium))
                    .textSelection(.enabled)
            }
            if !seg.originalText.isEmpty {
                Text(seg.originalText)
                    .font(.system(size: 13))
                    .foregroundStyle(.secondary)
                    .textSelection(.enabled)
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color(nsColor: .controlBackgroundColor))
        .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
    }

    private func exportFile(ext: String, content: String) {
        let formatter = DateFormatter()
        formatter.dateFormat = "yyyyMMdd-HHmm"

        let panel = NSSavePanel()
        panel.nameFieldStringValue = "LiveSub-会议记录-\(formatter.string(from: Date())).\(ext)"
        panel.canCreateDirectories = true
        if panel.runModal() == .OK, let url = panel.url {
            do {
                try content.write(to: url, atomically: true, encoding: .utf8)
                showToast("已导出：\(url.lastPathComponent)")
            } catch {
                showToast("导出失败：\(error.localizedDescription)")
            }
        }
    }

    private func showToast(_ text: String) {
        withAnimation { uiState.toastMessage = text }
        Task {
            try? await Task.sleep(for: .seconds(2.2))
            withAnimation {
                if uiState.toastMessage == text { uiState.toastMessage = nil }
            }
        }
    }
}
