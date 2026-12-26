package com.example.ui.screens

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.AdminPanelSettings
import androidx.compose.material.icons.outlined.ContentCopy
import androidx.compose.material.icons.outlined.GraphicEq
import androidx.compose.material.icons.outlined.RestartAlt
import androidx.compose.material.icons.outlined.Share
import androidx.compose.material.icons.outlined.Storage
import androidx.compose.material.icons.outlined.Tune
import androidx.compose.material3.Button
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilterChipDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Slider
import androidx.compose.material3.SliderDefaults
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.example.data.BotConfig
import com.example.ui.StudioUiState
import com.example.ui.components.StudioActionIconButton
import com.example.ui.components.StudioBrandHeader
import com.example.ui.components.copyToClipboard
import com.example.ui.components.shareTextFile
import com.example.ui.theme.CodeCanvas
import com.example.ui.theme.CodeString
import com.example.ui.theme.JetBrainsMonoFontFamily
import kotlin.math.roundToInt

@Composable
fun ConfigScreen(
    state: StudioUiState,
    envExport: () -> String,
    onUpdateConfig: ((BotConfig) -> BotConfig) -> Unit,
    onResetConfig: () -> Unit,
    onCopied: (String) -> Unit,
) {
    val context = LocalContext.current
    val cfg = state.config
    val generatedEnv = remember(cfg) { envExport() }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(MaterialTheme.colorScheme.background),
    ) {
        StudioBrandHeader(
            title = "Config Studio",
            subtitle = "Edits sync live into .env.example & bot.py",
            trailing = {
                StudioActionIconButton(
                    icon = Icons.Outlined.RestartAlt,
                    contentDescription = "Reset defaults",
                    testTag = "reset_config_button",
                    onClick = onResetConfig,
                )
            },
        )

        LazyColumn(
            modifier = Modifier
                .weight(1f)
                .fillMaxWidth()
                .widthIn(max = 720.dp)
                .align(Alignment.CenterHorizontally),
            contentPadding = PaddingValues(horizontal = 16.dp, vertical = 10.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            // Limits & Quotas Card
            item {
                ConfigCard(title = "Quotas & Limits", icon = Icons.Outlined.Tune) {
                    Text(
                        text = "Bot Display Handle",
                        style = MaterialTheme.typography.labelLarge,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    Spacer(modifier = Modifier.height(6.dp))
                    OutlinedTextField(
                        value = cfg.botHandle,
                        onValueChange = { v -> onUpdateConfig { it.copy(botHandle = v) } },
                        singleLine = true,
                        placeholder = { Text("@YourMediaBot") },
                        colors = configTextFieldColors(),
                        shape = RoundedCornerShape(12.dp),
                        modifier = Modifier
                            .fillMaxWidth()
                            .testTag("config_bot_handle"),
                    )

                    Spacer(modifier = Modifier.height(14.dp))
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                    ) {
                        Text("Daily Free Limit / User", style = MaterialTheme.typography.bodyLarge)
                        Text(
                            text = "${cfg.dailyLimit} / day",
                            style = MaterialTheme.typography.labelLarge.copy(
                                fontFamily = JetBrainsMonoFontFamily,
                                color = MaterialTheme.colorScheme.primary,
                            ),
                        )
                    }
                    Slider(
                        value = cfg.dailyLimit.toFloat(),
                        onValueChange = { v ->
                            onUpdateConfig { it.copy(dailyLimit = v.roundToInt().coerceIn(1, 50)) }
                        },
                        valueRange = 1f..50f,
                        steps = 48,
                        colors = SliderDefaults.colors(
                            thumbColor = MaterialTheme.colorScheme.primary,
                            activeTrackColor = MaterialTheme.colorScheme.primary,
                        ),
                        modifier = Modifier.testTag("config_daily_limit_slider"),
                    )

                    Spacer(modifier = Modifier.height(6.dp))
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                    ) {
                        Text("Max Upload Size (Bot API)", style = MaterialTheme.typography.bodyLarge)
                        Text(
                            text = "${cfg.maxFileSizeMb} MB",
                            style = MaterialTheme.typography.labelLarge.copy(
                                fontFamily = JetBrainsMonoFontFamily,
                                color = MaterialTheme.colorScheme.primary,
                            ),
                        )
                    }
                    Slider(
                        value = cfg.maxFileSizeMb.toFloat(),
                        onValueChange = { v ->
                            val rounded = (v * 2).roundToInt() / 2.0
                            onUpdateConfig { it.copy(maxFileSizeMb = rounded.coerceIn(10.0, 50.0)) }
                        },
                        valueRange = 10f..50f,
                        colors = SliderDefaults.colors(
                            thumbColor = MaterialTheme.colorScheme.primary,
                            activeTrackColor = MaterialTheme.colorScheme.primary,
                        ),
                        modifier = Modifier.testTag("config_max_size_slider"),
                    )
                    Text(
                        text = "Telegram cloud Bot API hard-caps uploads at 50 MB (49.5 MB adds safety margin).",
                        style = MaterialTheme.typography.bodyMedium.copy(fontSize = 12.sp),
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }

            // Media & Audio Card
            item {
                ConfigCard(title = "Media & Audio", icon = Icons.Outlined.GraphicEq) {
                    Text(
                        text = "Default MP3 Bitrate",
                        style = MaterialTheme.typography.labelLarge,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    Spacer(modifier = Modifier.height(8.dp))
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        listOf("128", "192", "256", "320").forEach { bitrate ->
                            val selected = cfg.audioBitrate == bitrate
                            FilterChip(
                                selected = selected,
                                onClick = { onUpdateConfig { it.copy(audioBitrate = bitrate) } },
                                label = { Text("${bitrate}k") },
                                colors = FilterChipDefaults.filterChipColors(
                                    selectedContainerColor = MaterialTheme.colorScheme.primaryContainer,
                                    selectedLabelColor = MaterialTheme.colorScheme.onPrimaryContainer,
                                ),
                                modifier = Modifier
                                    .weight(1f)
                                    .testTag("bitrate_chip_$bitrate"),
                            )
                        }
                    }

                    Spacer(modifier = Modifier.height(10.dp))
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.SpaceBetween,
                    ) {
                        Column(modifier = Modifier.weight(1f)) {
                            Text("Instagram Photo Carousels", style = MaterialTheme.typography.bodyLarge)
                            Text(
                                "Use gallery-dl fallback when yt-dlp skips multi-photo posts",
                                style = MaterialTheme.typography.bodyMedium.copy(fontSize = 12.sp),
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                        Spacer(modifier = Modifier.width(12.dp))
                        Switch(
                            checked = cfg.enableGalleryDl,
                            onCheckedChange = { checked ->
                                onUpdateConfig { it.copy(enableGalleryDl = checked) }
                            },
                            modifier = Modifier.testTag("config_gallery_dl_switch"),
                        )
                    }
                }
            }

            // Admin & Security Card
            item {
                ConfigCard(title = "Admin & Security", icon = Icons.Outlined.AdminPanelSettings) {
                    Text(
                        text = "Admin Telegram User ID(s)",
                        style = MaterialTheme.typography.labelLarge,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    Spacer(modifier = Modifier.height(6.dp))
                    OutlinedTextField(
                        value = cfg.adminIds,
                        onValueChange = { v -> onUpdateConfig { it.copy(adminIds = v) } },
                        singleLine = true,
                        placeholder = { Text("123456789, 987654321") },
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Text),
                        supportingText = { Text("Comma-separated IDs allowed to run /admin") },
                        colors = configTextFieldColors(),
                        shape = RoundedCornerShape(12.dp),
                        modifier = Modifier
                            .fillMaxWidth()
                            .testTag("config_admin_ids"),
                    )

                    Spacer(modifier = Modifier.height(8.dp))
                    Text(
                        text = "Cookies File Path (optional)",
                        style = MaterialTheme.typography.labelLarge,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    Spacer(modifier = Modifier.height(6.dp))
                    OutlinedTextField(
                        value = cfg.cookiesFile,
                        onValueChange = { v -> onUpdateConfig { it.copy(cookiesFile = v) } },
                        singleLine = true,
                        placeholder = { Text("/app/cookies.txt") },
                        supportingText = { Text("Helps with age-restricted YouTube or IG logins") },
                        colors = configTextFieldColors(),
                        shape = RoundedCornerShape(12.dp),
                        modifier = Modifier
                            .fillMaxWidth()
                            .testTag("config_cookies_path"),
                    )
                }
            }

            // Runtime & Storage Card
            item {
                ConfigCard(title = "Runtime & SQLite", icon = Icons.Outlined.Storage) {
                    Text(
                        text = "SQLite Database Path",
                        style = MaterialTheme.typography.labelLarge,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    Spacer(modifier = Modifier.height(6.dp))
                    OutlinedTextField(
                        value = cfg.dbPath,
                        onValueChange = { v -> onUpdateConfig { it.copy(dbPath = v) } },
                        singleLine = true,
                        colors = configTextFieldColors(),
                        shape = RoundedCornerShape(12.dp),
                        modifier = Modifier
                            .fillMaxWidth()
                            .testTag("config_db_path"),
                    )
                    Spacer(modifier = Modifier.height(12.dp))
                    Text(
                        text = "Max Concurrent Downloads",
                        style = MaterialTheme.typography.labelLarge,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    Spacer(modifier = Modifier.height(6.dp))
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        listOf(1, 2, 3, 5).forEach { count ->
                            FilterChip(
                                selected = cfg.maxConcurrentDownloads == count,
                                onClick = {
                                    onUpdateConfig { it.copy(maxConcurrentDownloads = count) }
                                },
                                label = { Text("$count") },
                                colors = FilterChipDefaults.filterChipColors(
                                    selectedContainerColor = MaterialTheme.colorScheme.primaryContainer,
                                    selectedLabelColor = MaterialTheme.colorScheme.onPrimaryContainer,
                                ),
                                modifier = Modifier
                                    .weight(1f)
                                    .testTag("concurrency_chip_$count"),
                            )
                        }
                    }
                }
            }

            // Generated .env Preview & Export
            item {
                Surface(
                    color = CodeCanvas,
                    shape = RoundedCornerShape(14.dp),
                    modifier = Modifier
                        .fillMaxWidth()
                        .border(1.dp, MaterialTheme.colorScheme.outline, RoundedCornerShape(14.dp)),
                ) {
                    Column(modifier = Modifier.padding(14.dp)) {
                        Text(
                            text = "Generated .env Export",
                            style = MaterialTheme.typography.titleMedium,
                            color = MaterialTheme.colorScheme.onSurface,
                        )
                        Spacer(modifier = Modifier.height(8.dp))
                        Text(
                            text = generatedEnv,
                            style = MaterialTheme.typography.labelSmall.copy(
                                fontFamily = JetBrainsMonoFontFamily,
                                color = CodeString,
                                lineHeight = 16.sp,
                            ),
                        )
                        Spacer(modifier = Modifier.height(12.dp))
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            OutlinedButton(
                                onClick = { shareTextFile(context, ".env", generatedEnv) },
                                modifier = Modifier
                                    .weight(1f)
                                    .testTag("share_env_button"),
                            ) {
                                Icon(Icons.Outlined.Share, contentDescription = null, modifier = Modifier.size(16.dp))
                                Spacer(modifier = Modifier.width(6.dp))
                                Text("Share .env")
                            }
                            Button(
                                onClick = {
                                    copyToClipboard(context, ".env", generatedEnv)
                                    onCopied("Copied .env configuration")
                                },
                                modifier = Modifier
                                    .weight(1f)
                                    .testTag("copy_env_button"),
                            ) {
                                Icon(Icons.Outlined.ContentCopy, contentDescription = null, modifier = Modifier.size(16.dp))
                                Spacer(modifier = Modifier.width(6.dp))
                                Text("Copy .env", fontWeight = FontWeight.SemiBold)
                            }
                        }
                    }
                }
                Spacer(modifier = Modifier.height(12.dp))
            }
        }
    }
}

@Composable
private fun ConfigCard(
    title: String,
    icon: ImageVector,
    content: @Composable () -> Unit,
) {
    Surface(
        color = MaterialTheme.colorScheme.surface,
        shape = RoundedCornerShape(16.dp),
        modifier = Modifier
            .fillMaxWidth()
            .border(1.dp, MaterialTheme.colorScheme.outline, RoundedCornerShape(16.dp)),
    ) {
        Column(modifier = Modifier.padding(16.dp)) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Icon(
                    imageVector = icon,
                    contentDescription = null,
                    tint = MaterialTheme.colorScheme.primary,
                    modifier = Modifier.size(20.dp),
                )
                Text(
                    text = title,
                    style = MaterialTheme.typography.titleLarge,
                    color = MaterialTheme.colorScheme.onSurface,
                )
            }
            Spacer(modifier = Modifier.height(12.dp))
            content()
        }
    }
}

@Composable
private fun configTextFieldColors() = OutlinedTextFieldDefaults.colors(
    focusedBorderColor = MaterialTheme.colorScheme.primary,
    unfocusedBorderColor = MaterialTheme.colorScheme.outline,
    focusedContainerColor = MaterialTheme.colorScheme.background,
    unfocusedContainerColor = MaterialTheme.colorScheme.background,
)
