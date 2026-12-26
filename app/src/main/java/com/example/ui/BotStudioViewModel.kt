package com.example.ui

import android.app.Application
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.example.data.BotConfig
import com.example.data.BotFile
import com.example.data.BotRepository
import com.example.data.ChatMessage
import com.example.data.ChecklistEntry
import com.example.data.DeployPlatform
import com.example.data.DeployStepData
import com.example.data.MediaScenario
import com.example.data.MessageSender
import com.example.data.QualityOption
import com.example.data.StudioTab
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.UUID

data class StudioUiState(
    val activeTab: StudioTab = StudioTab.CODE,
    val files: List<BotFile> = emptyList(),
    val selectedFileId: String = "bot_py",
    val searchQuery: String = "",
    val showSearchBar: Boolean = false,
    val showLineNumbers: Boolean = true,
    val config: BotConfig = BotConfig(),
    val messages: List<ChatMessage> = emptyList(),
    val previewInput: String = "",
    val isDownloading: Boolean = false,
    val usedToday: Int = 1,
    val totalSimulatedDownloads: Int = 42,
    val simulatedUsers: Int = 18,
    val deployPlatform: DeployPlatform = DeployPlatform.RAILWAY,
    val checklistItems: List<ChecklistEntry> = emptyList(),
    val completedChecklistIds: Set<String> = emptySet(),
    val snackbarEvent: String? = null,
) {
    val selectedFile: BotFile?
        get() = files.firstOrNull { it.id == selectedFileId } ?: files.firstOrNull()

    val remainingToday: Int
        get() = (config.dailyLimit - usedToday).coerceAtLeast(0)
}

class BotStudioViewModel(application: Application) : AndroidViewModel(application) {

    private val repository = BotRepository(application)
    private var downloadJob: Job? = null

    private val _uiState = MutableStateFlow(StudioUiState())
    val uiState: StateFlow<StudioUiState> = _uiState.asStateFlow()

    init {
        val loadedFiles = repository.loadBotFiles()
        val savedConfig = repository.loadConfig()
        val checklist = repository.defaultChecklist()
        val completed = repository.loadChecklistState()

        _uiState.value = StudioUiState(
            files = loadedFiles,
            selectedFileId = loadedFiles.firstOrNull()?.id ?: "bot_py",
            config = savedConfig,
            messages = buildInitialWelcomeMessages(savedConfig),
            checklistItems = checklist,
            completedChecklistIds = completed,
        )
    }

    fun selectTab(tab: StudioTab) {
        _uiState.update { it.copy(activeTab = tab) }
    }

    fun selectFile(fileId: String) {
        _uiState.update { it.copy(selectedFileId = fileId) }
    }

    fun toggleSearchBar() {
        _uiState.update {
            it.copy(
                showSearchBar = !it.showSearchBar,
                searchQuery = if (it.showSearchBar) "" else it.searchQuery,
            )
        }
    }

    fun updateSearchQuery(query: String) {
        _uiState.update { it.copy(searchQuery = query) }
    }

    fun toggleLineNumbers() {
        _uiState.update { it.copy(showLineNumbers = !it.showLineNumbers) }
    }

    fun resolveFileContent(file: BotFile): String {
        return repository.applyConfigToFile(file, _uiState.value.config)
    }

    fun buildEnvExport(): String {
        return repository.buildEnvContent(_uiState.value.config)
    }

    fun getDeploySteps(platform: DeployPlatform): List<DeployStepData> {
        return repository.deploySteps(platform)
    }

    fun updateConfig(transform: (BotConfig) -> BotConfig) {
        val updated = transform(_uiState.value.config)
        repository.saveConfig(updated)
        _uiState.update { it.copy(config = updated) }
    }

    fun resetConfig() {
        val defaults = BotConfig()
        repository.saveConfig(defaults)
        _uiState.update {
            it.copy(
                config = defaults,
                snackbarEvent = "Config reset to defaults",
            )
        }
    }

    fun selectDeployPlatform(platform: DeployPlatform) {
        _uiState.update { it.copy(deployPlatform = platform) }
    }

    fun toggleChecklistItem(id: String) {
        _uiState.update { state ->
            val next = if (id in state.completedChecklistIds) {
                state.completedChecklistIds - id
            } else {
                state.completedChecklistIds + id
            }
            repository.saveChecklistState(next)
            state.copy(completedChecklistIds = next)
        }
    }

    fun postSnackbar(message: String) {
        _uiState.update { it.copy(snackbarEvent = message) }
    }

    fun clearSnackbar() {
        _uiState.update { it.copy(snackbarEvent = null) }
    }

    // ---- Interactive Telegram Bot Preview Logic ----

    fun updatePreviewInput(text: String) {
        _uiState.update { it.copy(previewInput = text) }
    }

    fun sendStartCommand() {
        val cfg = _uiState.value.config
        val rem = _uiState.value.remainingToday
        appendMessage(userMsg("/start"))
        appendMessage(
            ChatMessage(
                id = newId(),
                sender = MessageSender.BOT,
                header = "Welcome to ${cfg.botHandle}",
                text = "Paste any public link and pick your preferred quality.\n\n" +
                    "Supported: YouTube, Instagram Reels & Carousels, TikTok, X/Twitter, Facebook, Reddit, and 1,000+ yt-dlp sites.\n\n" +
                    "Daily quota: $rem/${cfg.dailyLimit} left today\n" +
                    "Upload cap: ${cfg.maxFileSizeMb.toInt()} MB (Bot API)",
                timestamp = nowTime(),
                subMeta = "Commands: /quota  /admin  /start",
            )
        )
    }

    fun sendQuotaCommand() {
        val state = _uiState.value
        appendMessage(userMsg("/quota"))
        appendMessage(
            ChatMessage(
                id = newId(),
                sender = MessageSender.BOT,
                header = "Daily Download Quota",
                text = "Used today: ${state.usedToday}/${state.config.dailyLimit}\n" +
                    "Remaining: ${state.remainingToday}\n" +
                    "Resets automatically at 00:00 UTC.",
                timestamp = nowTime(),
            )
        )
    }

    fun sendAdminCommand() {
        val state = _uiState.value
        appendMessage(userMsg("/admin"))
        appendMessage(
            ChatMessage(
                id = newId(),
                sender = MessageSender.BOT,
                header = "Admin Stats (Preview)",
                text = "Total users: ${state.simulatedUsers}\n" +
                    "Total downloads: ${state.totalSimulatedDownloads}\n" +
                    "Downloads today: ${state.usedToday + 9}\n" +
                    "Daily limit/user: ${state.config.dailyLimit}\n" +
                    "Top: YouTube (19) • Instagram (13) • TikTok (10)",
                timestamp = nowTime(),
                subMeta = "ADMIN_IDS=${state.config.adminIds.ifBlank { "not set" }}",
            )
        )
    }

    fun resetPreviewChat() {
        downloadJob?.cancel()
        _uiState.update {
            it.copy(
                messages = buildInitialWelcomeMessages(it.config),
                isDownloading = false,
                usedToday = 0,
                snackbarEvent = "Preview chat & daily counter reset",
            )
        }
    }

    fun submitPreviewText() {
        val raw = _uiState.value.previewInput.trim()
        if (raw.isEmpty()) return
        _uiState.update { it.copy(previewInput = "") }

        when {
            raw.equals("/start", true) -> sendStartCommand()
            raw.equals("/help", true) -> sendStartCommand()
            raw.equals("/quota", true) -> sendQuotaCommand()
            raw.equals("/admin", true) -> sendAdminCommand()
            raw.startsWith("http://", true) || raw.startsWith("https://", true) -> {
                val detected = inferScenarioFromUrl(raw)
                sendScenario(detected, customUrl = raw)
            }
            else -> {
                appendMessage(userMsg(raw))
                appendMessage(
                    ChatMessage(
                        id = newId(),
                        sender = MessageSender.BOT,
                        text = "Send a valid http/https link from YouTube, Instagram, TikTok, X, Facebook, or Reddit — or tap a sample chip below.",
                        timestamp = nowTime(),
                        isError = true,
                    )
                )
            }
        }
    }

    fun sendScenario(scenario: MediaScenario, customUrl: String? = null) {
        val urlText = customUrl ?: scenario.sampleUrl
        appendMessage(userMsg(urlText))

        if (scenario.errorText != null) {
            appendMessage(
                ChatMessage(
                    id = newId(),
                    sender = MessageSender.BOT,
                    header = "Download Unavailable",
                    text = scenario.errorText,
                    timestamp = nowTime(),
                    isError = true,
                )
            )
            return
        }

        val state = _uiState.value
        if (state.usedToday >= state.config.dailyLimit) {
            appendMessage(
                ChatMessage(
                    id = newId(),
                    sender = MessageSender.BOT,
                    header = "Daily Limit Reached",
                    text = "You've used ${state.config.dailyLimit}/${state.config.dailyLimit} free downloads today. Resets at 00:00 UTC.",
                    timestamp = nowTime(),
                    isError = true,
                )
            )
            return
        }

        appendMessage(
            ChatMessage(
                id = newId(),
                sender = MessageSender.BOT,
                header = scenario.title,
                text = if (scenario.isCarousel) {
                    "Instagram carousel detected. Choose whether to download all ${scenario.carouselCount} items via gallery-dl."
                } else {
                    "Choose download quality:"
                },
                subMeta = "${scenario.platform} • ${scenario.duration}",
                timestamp = nowTime(),
                showQualityButtons = true,
                isCarousel = scenario.isCarousel,
                carouselCount = scenario.carouselCount,
                scenario = scenario,
            )
        )
    }

    fun onQualitySelected(messageId: String, choice: QualityOption) {
        val msg = _uiState.value.messages.firstOrNull { it.id == messageId } ?: return
        val scenario = msg.scenario ?: return
        if (_uiState.value.isDownloading) {
            postSnackbar("Wait for the current preview download to finish")
            return
        }

        // Disable buttons on original selector message
        _uiState.update { state ->
            state.copy(
                messages = state.messages.map {
                    if (it.id == messageId) it.copy(buttonsConsumed = true) else it
                }
            )
        }

        val progressId = newId()
        appendMessage(
            ChatMessage(
                id = progressId,
                sender = MessageSender.BOT,
                header = "Preparing ${choice.label}...",
                text = scenario.title,
                timestamp = nowTime(),
                progressPercent = 0,
                progressDetail = "Connecting to ${scenario.platform}",
            )
        )

        downloadJob?.cancel()
        downloadJob = viewModelScope.launch {
            _uiState.update { it.copy(isDownloading = true) }

            val steps = listOf(
                Triple(18, "2.1 MB/s • ETA 5s", "Downloading stream"),
                Triple(44, "3.4 MB/s • ETA 3s", "Downloading stream"),
                Triple(76, "3.8 MB/s • ETA 1s", "Downloading stream"),
                Triple(100, if (choice == QualityOption.AUDIO) "Converting to MP3 (${_uiState.value.config.audioBitrate} kbps)" else "Merging streams via FFmpeg", "Finalizing"),
            )

            for ((pct, detail, label) in steps) {
                delay(420)
                updateMessage(progressId) {
                    it.copy(
                        header = label,
                        progressPercent = pct,
                        progressDetail = detail,
                    )
                }
            }

            delay(300)
            val maxMb = _uiState.value.config.maxFileSizeMb
            if (choice.estSizeMb > maxMb) {
                updateMessage(progressId) {
                    it.copy(
                        header = "File Exceeds ${maxMb.toInt()} MB Limit",
                        text = "${choice.label} is ~${choice.estSizeMb} MB, above Telegram's Bot API cap.\nSelect 480p, 360p, or MP3 Audio instead.",
                        progressPercent = null,
                        progressDetail = null,
                        isError = true,
                    )
                }
            } else {
                _uiState.update {
                    it.copy(
                        usedToday = it.usedToday + 1,
                        totalSimulatedDownloads = it.totalSimulatedDownloads + 1,
                    )
                }
                val remaining = _uiState.value.remainingToday
                val formatLabel = when (choice) {
                    QualityOption.AUDIO -> "MP3 • ${_uiState.value.config.audioBitrate} kbps"
                    QualityOption.CAROUSEL -> "${scenario.carouselCount} photos • Media group"
                    else -> "${choice.label} MP4 • ${choice.estSizeMb} MB"
                }
                updateMessage(progressId) {
                    it.copy(
                        header = "Sent & Temp Files Deleted",
                        text = "${scenario.title}\nRemaining today: $remaining/${_uiState.value.config.dailyLimit}",
                        subMeta = "${scenario.platform} • $formatLabel",
                        progressPercent = null,
                        progressDetail = null,
                        isSuccess = true,
                        mediaBadge = formatLabel,
                    )
                }
            }

            _uiState.update { it.copy(isDownloading = false) }
        }
    }

    fun onCancelSelection(messageId: String) {
        _uiState.update { state ->
            state.copy(
                messages = state.messages.map {
                    if (it.id == messageId) {
                        it.copy(
                            buttonsConsumed = true,
                            showQualityButtons = false,
                            text = "Download cancelled.",
                        )
                    } else it
                }
            )
        }
    }

    private fun inferScenarioFromUrl(url: String): MediaScenario {
        val low = url.lowercase(Locale.ROOT)
        return when {
            "instagram.com" in low -> MediaScenario.IG_CAROUSEL
            "tiktok.com" in low -> MediaScenario.TIKTOK
            "x.com" in low || "twitter.com" in low -> MediaScenario.X_TWITTER
            "reddit.com" in low || "redd.it" in low -> MediaScenario.REDDIT
            else -> MediaScenario.YOUTUBE
        }
    }

    private fun buildInitialWelcomeMessages(cfg: BotConfig): List<ChatMessage> = listOf(
        ChatMessage(
            id = newId(),
            sender = MessageSender.BOT,
            header = "Interactive Preview • ${cfg.botHandle}",
            text = "Try the exact Telegram bot UX offline. Tap a platform link chip below or type /start, /quota, or /admin to inspect responses.",
            subMeta = "Real Python source lives in the Code tab",
            timestamp = nowTime(),
        ),
    )

    private fun appendMessage(message: ChatMessage) {
        _uiState.update { it.copy(messages = it.messages + message) }
    }

    private fun updateMessage(id: String, transform: (ChatMessage) -> ChatMessage) {
        _uiState.update { state ->
            state.copy(messages = state.messages.map { if (it.id == id) transform(it) else it })
        }
    }

    private fun userMsg(text: String) = ChatMessage(
        id = newId(),
        sender = MessageSender.USER,
        text = text,
        timestamp = nowTime(),
    )

    private fun newId(): String = UUID.randomUUID().toString().take(8)

    private fun nowTime(): String {
        val fmt = SimpleDateFormat("HH:mm", Locale.getDefault())
        return fmt.format(Date())
    }
}
