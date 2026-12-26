package com.example.data

import android.content.Context
import android.content.SharedPreferences

class BotRepository(private val context: Context) {

    private val prefs: SharedPreferences =
        context.getSharedPreferences("botforge_prefs", Context.MODE_PRIVATE)

    fun loadBotFiles(): List<BotFile> {
        val specs = listOf(
            Quad("bot_py", "bot.py", "bot/bot.py", FileKind.PYTHON, "Async PTB v21+ & yt-dlp engine"),
            Quad("requirements", "requirements.txt", "bot/requirements.txt", FileKind.TEXT, "Python packages"),
            Quad("env_example", ".env.example", "bot/env.example", FileKind.ENV, "Environment config"),
            Quad("dockerfile", "Dockerfile", "bot/Dockerfile", FileKind.DOCKER, "Python 3.12 + FFmpeg"),
            Quad("procfile", "Procfile", "bot/Procfile", FileKind.TEXT, "Worker start command"),
            Quad("readme", "README.md", "bot/README.md", FileKind.MARKDOWN, "Run & deploy guide"),
        )
        return specs.map { (id, name, path, kind, summary) ->
            val content = runCatching {
                context.assets.open(path).bufferedReader().use { it.readText() }
            }.getOrElse { "# Could not read asset: $path" }
            BotFile(
                id = id,
                displayName = name,
                assetPath = path,
                kind = kind,
                summary = summary,
                rawContent = content,
            )
        }
    }

    fun applyConfigToFile(file: BotFile, config: BotConfig): String {
        return when (file.id) {
            "env_example" -> buildEnvContent(config)
            "bot_py" -> file.rawContent
                .replace(
                    """os.getenv("DAILY_LIMIT", "5")""",
                    """os.getenv("DAILY_LIMIT", "${config.dailyLimit}")""",
                )
                .replace(
                    """os.getenv("MAX_FILE_SIZE_MB", "49.5")""",
                    """os.getenv("MAX_FILE_SIZE_MB", "${config.maxFileSizeMb}")""",
                )
                .replace(
                    """os.getenv("AUDIO_BITRATE", "192")""",
                    """os.getenv("AUDIO_BITRATE", "${config.audioBitrate}")""",
                )
                .replace(
                    """os.getenv("ENABLE_GALLERY_DL", "true")""",
                    """os.getenv("ENABLE_GALLERY_DL", "${config.enableGalleryDl}")""",
                )
                .replace(
                    """os.getenv("DB_PATH", "bot_stats.sqlite3")""",
                    """os.getenv("DB_PATH", "${config.dbPath}")""",
                )
                .replace(
                    """os.getenv("MAX_CONCURRENT_DOWNLOADS", "3")""",
                    """os.getenv("MAX_CONCURRENT_DOWNLOADS", "${config.maxConcurrentDownloads}")""",
                )
                .replace(
                    """os.getenv("LOG_LEVEL", "INFO")""",
                    """os.getenv("LOG_LEVEL", "${config.logLevel}")""",
                )
            else -> file.rawContent
        }
    }

    fun buildEnvContent(config: BotConfig): String {
        val cleanAdmins = config.adminIds.trim().ifEmpty { "123456789" }
        return buildString {
            appendLine("# Telegram Bot Token from @BotFather (REQUIRED)")
            appendLine("BOT_TOKEN=YOUR_TELEGRAM_BOT_TOKEN")
            appendLine()
            appendLine("# Bot username (reference): ${config.botHandle.ifBlank { "@MediaFetchBot" }}")
            appendLine()
            appendLine("# Comma-separated numeric Telegram user IDs allowed to run /admin")
            appendLine("ADMIN_IDS=$cleanAdmins")
            appendLine()
            appendLine("# Daily free download limit per user (resets at 00:00 UTC)")
            appendLine("DAILY_LIMIT=${config.dailyLimit}")
            appendLine()
            appendLine("# Max upload size in MB (Telegram Bot API limit is 50 MB)")
            appendLine("MAX_FILE_SIZE_MB=${config.maxFileSizeMb}")
            appendLine()
            appendLine("# Default MP3 audio bitrate in kbps (128, 192, 256, 320)")
            appendLine("AUDIO_BITRATE=${config.audioBitrate}")
            appendLine()
            appendLine("# Enable gallery-dl fallback for Instagram photo carousels")
            appendLine("ENABLE_GALLERY_DL=${config.enableGalleryDl}")
            appendLine()
            appendLine("# SQLite database path for user stats & daily quotas")
            appendLine("DB_PATH=${config.dbPath.ifBlank { "bot_stats.sqlite3" }}")
            appendLine()
            appendLine("# Optional cookies.txt path for age-restricted or IG posts")
            appendLine("COOKIES_FILE=${config.cookiesFile.trim()}")
            appendLine()
            appendLine("# Max concurrent downloads on small free hosting tiers")
            appendLine("MAX_CONCURRENT_DOWNLOADS=${config.maxConcurrentDownloads}")
            appendLine()
            appendLine("# Logging level (DEBUG, INFO, WARNING, ERROR)")
            appendLine("LOG_LEVEL=${config.logLevel}")
        }.trimEnd()
    }

    fun loadConfig(): BotConfig {
        return BotConfig(
            botHandle = prefs.getString("bot_handle", "@MediaFetchBot") ?: "@MediaFetchBot",
            dailyLimit = prefs.getInt("daily_limit", 5),
            maxFileSizeMb = prefs.getFloat("max_file_mb", 49.5f).toDouble(),
            audioBitrate = prefs.getString("audio_bitrate", "192") ?: "192",
            adminIds = prefs.getString("admin_ids", "123456789") ?: "123456789",
            enableGalleryDl = prefs.getBoolean("enable_gallery_dl", true),
            maxConcurrentDownloads = prefs.getInt("max_concurrent", 3),
            dbPath = prefs.getString("db_path", "bot_stats.sqlite3") ?: "bot_stats.sqlite3",
            cookiesFile = prefs.getString("cookies_file", "") ?: "",
            logLevel = prefs.getString("log_level", "INFO") ?: "INFO",
        )
    }

    fun saveConfig(config: BotConfig) {
        prefs.edit()
            .putString("bot_handle", config.botHandle)
            .putInt("daily_limit", config.dailyLimit)
            .putFloat("max_file_mb", config.maxFileSizeMb.toFloat())
            .putString("audio_bitrate", config.audioBitrate)
            .putString("admin_ids", config.adminIds)
            .putBoolean("enable_gallery_dl", config.enableGalleryDl)
            .putInt("max_concurrent", config.maxConcurrentDownloads)
            .putString("db_path", config.dbPath)
            .putString("cookies_file", config.cookiesFile)
            .putString("log_level", config.logLevel)
            .apply()
    }

    fun loadChecklistState(): Set<String> {
        return prefs.getStringSet("deploy_checklist", emptySet())?.toSet() ?: emptySet()
    }

    fun saveChecklistState(completed: Set<String>) {
        prefs.edit().putStringSet("deploy_checklist", completed).apply()
    }

    fun defaultChecklist(): List<ChecklistEntry> = listOf(
        ChecklistEntry("botfather", "Create bot with @BotFather", "Run /newbot and copy your BOT_TOKEN"),
        ChecklistEntry("admin_id", "Find your Telegram User ID", "Message @userinfobot and paste into Config"),
        ChecklistEntry("ffmpeg", "Install or bundle FFmpeg", "Required for HD merge & MP3 conversion"),
        ChecklistEntry("env", "Set environment variables", "Add BOT_TOKEN, ADMIN_IDS, DAILY_LIMIT"),
        ChecklistEntry("test_link", "Test a link & MP3 export", "Verify quality buttons and temp file cleanup"),
        ChecklistEntry("deploy", "Deploy to Railway or Render", "Push files to GitHub and deploy via Docker"),
    )

    fun deploySteps(platform: DeployPlatform): List<DeployStepData> = when (platform) {
        DeployPlatform.LOCAL -> listOf(
            DeployStepData(
                1,
                "Install Python 3.11+ and FFmpeg",
                "FFmpeg merges high-resolution video/audio streams and extracts MP3 audio.",
                "# macOS\nbrew install ffmpeg\n\n# Ubuntu / Debian\nsudo apt install ffmpeg\n\n# Windows\nwinget install Gyan.FFmpeg",
            ),
            DeployStepData(
                2,
                "Create a virtual environment",
                "Isolate dependencies so yt-dlp stays cleanly updated.",
                "python -m venv .venv\nsource .venv/bin/activate\npip install -r requirements.txt",
                "Windows PowerShell: .venv\\Scripts\\Activate.ps1",
            ),
            DeployStepData(
                3,
                "Configure your .env file",
                "Copy your customized .env from the Config tab and add your real token from @BotFather.",
                "cp .env.example .env\n# Edit .env and paste BOT_TOKEN=...",
            ),
            DeployStepData(
                4,
                "Run the bot",
                "Start async polling. Press Ctrl+C anytime to stop gracefully.",
                "python bot.py",
                "Never commit .env or cookies.txt to Git!",
            ),
        )
        DeployPlatform.RAILWAY -> listOf(
            DeployStepData(
                1,
                "Push bot files to GitHub",
                "Include bot.py, requirements.txt, Dockerfile, Procfile, and .env.example.",
                "git init\ngit add bot.py requirements.txt Dockerfile Procfile README.md\ngit commit -m \"Add media downloader bot\"\ngit push -u origin main",
            ),
            DeployStepData(
                2,
                "Create a Railway project",
                "Sign in at railway.app, click New Project -> Deploy from GitHub Repo, and pick your repo.",
                null,
                "Railway automatically detects Dockerfile and installs FFmpeg.",
            ),
            DeployStepData(
                3,
                "Add environment variables",
                "Open your service -> Variables tab and paste BOT_TOKEN, ADMIN_IDS, and DAILY_LIMIT.",
                "BOT_TOKEN=your_token_here\nADMIN_IDS=123456789\nDAILY_LIMIT=5\nMAX_FILE_SIZE_MB=49.5",
            ),
            DeployStepData(
                4,
                "Verify live logs",
                "Watch Deploy Logs for the confirmation line indicating polling has started.",
                "Bot started | daily_limit=5 | max_mb=49.5",
                "Add a Railway Volume mounted at /data and set DB_PATH=/data/bot_stats.sqlite3 to keep stats across redeploys.",
            ),
        )
        DeployPlatform.RENDER -> listOf(
            DeployStepData(
                1,
                "Push repository to GitHub",
                "Render pulls directly from your GitHub repo.",
                "git add bot.py requirements.txt Dockerfile\ngit commit -m \"Deploy to Render\"\ngit push",
            ),
            DeployStepData(
                2,
                "Create a Free Web Service",
                "On render.com click New -> Web Service -> Free plan, then select Runtime: Docker.",
                null,
                "bot.py detects Render's PORT env var and starts an OK health endpoint automatically.",
            ),
            DeployStepData(
                3,
                "Set Environment Variables",
                "Under Environment, add BOT_TOKEN, ADMIN_IDS, DAILY_LIMIT, and AUDIO_BITRATE.",
                "BOT_TOKEN=your_token_here\nADMIN_IDS=123456789\nDAILY_LIMIT=5\nENABLE_GALLERY_DL=true",
            ),
            DeployStepData(
                4,
                "Keep free tier responsive",
                "Render free web services spin down after 15 minutes of inactivity. Point a free UptimeRobot HTTP check at your service URL every 10 minutes if desired.",
                null,
                "Note: Ephemeral disk resets SQLite stats on restart unless upgraded to a persistent disk.",
            ),
        )
    }

    private data class Quad(
        val id: String,
        val name: String,
        val path: String,
        val kind: FileKind,
        val summary: String,
    )
}
