package com.example.data

enum class StudioTab(val label: String) {
    CODE("Code"),
    PREVIEW("Preview"),
    CONFIG("Config"),
    DEPLOY("Deploy"),
}

enum class FileKind {
    PYTHON,
    TEXT,
    DOCKER,
    ENV,
    MARKDOWN,
}

data class BotFile(
    val id: String,
    val displayName: String,
    val assetPath: String,
    val kind: FileKind,
    val summary: String,
    val rawContent: String,
)

data class BotConfig(
    val botHandle: String = "@MediaFetchBot",
    val dailyLimit: Int = 5,
    val maxFileSizeMb: Double = 49.5,
    val audioBitrate: String = "192",
    val adminIds: String = "123456789",
    val enableGalleryDl: Boolean = true,
    val maxConcurrentDownloads: Int = 3,
    val dbPath: String = "bot_stats.sqlite3",
    val cookiesFile: String = "",
    val logLevel: String = "INFO",
)

enum class QualityOption(val code: String, val label: String, val estSizeMb: Double) {
    BEST("best", "Best", 42.6),
    Q1080("1080", "1080p", 58.4),
    Q720("720", "720p", 26.8),
    Q480("480", "480p", 14.2),
    Q360("360", "360p", 8.5),
    AUDIO("audio", "MP3", 4.1),
    CAROUSEL("carousel", "All Items", 11.6),
}

enum class MediaScenario(
    val label: String,
    val sampleUrl: String,
    val platform: String,
    val title: String,
    val duration: String,
    val isCarousel: Boolean = false,
    val carouselCount: Int = 1,
    val errorText: String? = null,
) {
    YOUTUBE(
        label = "YouTube",
        sampleUrl = "https://youtu.be/dQw4w9WgXcQ",
        platform = "YouTube",
        title = "City Timelapse in 4K — Night Lights",
        duration = "3:42",
    ),
    IG_CAROUSEL(
        label = "IG Carousel",
        sampleUrl = "https://www.instagram.com/p/C9xDemoPost/",
        platform = "Instagram",
        title = "Kyoto Autumn Photo Carousel",
        duration = "6 items",
        isCarousel = true,
        carouselCount = 6,
    ),
    TIKTOK(
        label = "TikTok",
        sampleUrl = "https://www.tiktok.com/@creator/video/7390012",
        platform = "TikTok",
        title = "60-Second Espresso Dial-In Guide",
        duration = "0:58",
    ),
    X_TWITTER(
        label = "X / Twitter",
        sampleUrl = "https://x.com/NASA/status/18234567890",
        platform = "X / Twitter",
        title = "Rocket Launch Booster Landing",
        duration = "1:15",
    ),
    REDDIT(
        label = "Reddit",
        sampleUrl = "https://www.reddit.com/r/nature/comments/abc/clip/",
        platform = "Reddit",
        title = "Alpine Sunrise Above the Clouds",
        duration = "0:41",
    ),
    PRIVATE_ERR(
        label = "Error Demo",
        sampleUrl = "https://www.instagram.com/p/PrivateOnly99/",
        platform = "Instagram",
        title = "Private Account Post",
        duration = "",
        errorText = "This media is private. Only public posts can be downloaded.",
    ),
}

enum class MessageSender {
    USER,
    BOT,
}

data class ChatMessage(
    val id: String,
    val sender: MessageSender,
    val text: String,
    val timestamp: String,
    val header: String? = null,
    val subMeta: String? = null,
    val isCodeBlock: Boolean = false,
    val showQualityButtons: Boolean = false,
    val isCarousel: Boolean = false,
    val carouselCount: Int = 1,
    val progressPercent: Int? = null,
    val progressDetail: String? = null,
    val isError: Boolean = false,
    val isSuccess: Boolean = false,
    val buttonsConsumed: Boolean = false,
    val scenario: MediaScenario? = null,
    val mediaBadge: String? = null,
)

enum class DeployPlatform(val label: String) {
    LOCAL("Local"),
    RAILWAY("Railway"),
    RENDER("Render"),
}

data class DeployStepData(
    val stepNumber: Int,
    val title: String,
    val description: String,
    val command: String? = null,
    val note: String? = null,
)

data class ChecklistEntry(
    val id: String,
    val title: String,
    val detail: String,
)
