package com.example.ui.screens

import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.spring
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material.icons.outlined.AudioFile
import androidx.compose.material.icons.outlined.CheckCircle
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material.icons.outlined.Collections
import androidx.compose.material.icons.outlined.ErrorOutline
import androidx.compose.material.icons.outlined.Refresh
import androidx.compose.material.icons.outlined.SmartToy
import androidx.compose.material.icons.outlined.VideoLibrary
import androidx.compose.material3.AssistChip
import androidx.compose.material3.AssistChipDefaults
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.FilledIconButton
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButtonDefaults
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.example.data.ChatMessage
import com.example.data.MediaScenario
import com.example.data.MessageSender
import com.example.data.QualityOption
import com.example.ui.StudioUiState
import com.example.ui.components.StatusPill
import com.example.ui.components.StudioActionIconButton
import com.example.ui.theme.AmberContainer
import com.example.ui.theme.AmberQuota
import com.example.ui.theme.BotBubble
import com.example.ui.theme.CoralContainer
import com.example.ui.theme.CoralError
import com.example.ui.theme.JetBrainsMonoFontFamily
import com.example.ui.theme.MintContainer
import com.example.ui.theme.MintOnline
import com.example.ui.theme.TelegramSky
import com.example.ui.theme.UserBubble

@Composable
fun PreviewScreen(
    state: StudioUiState,
    onInputChange: (String) -> Unit,
    onSubmitText: () -> Unit,
    onScenarioClick: (MediaScenario) -> Unit,
    onStartCmd: () -> Unit,
    onQuotaCmd: () -> Unit,
    onAdminCmd: () -> Unit,
    onQualityClick: (String, QualityOption) -> Unit,
    onCancelClick: (String) -> Unit,
    onResetChat: () -> Unit,
) {
    val listState = rememberLazyListState()

    LaunchedEffect(state.messages.size) {
        if (state.messages.isNotEmpty()) {
            listState.animateScrollToItem(state.messages.lastIndex)
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(MaterialTheme.colorScheme.background)
            .imePadding(),
    ) {
        // Authentic Telegram-style Bot Top Bar
        Surface(
            color = MaterialTheme.colorScheme.surface,
            tonalElevation = 2.dp,
            modifier = Modifier.fillMaxWidth(),
        ) {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 16.dp, vertical = 10.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Box(
                    modifier = Modifier
                        .size(40.dp)
                        .clip(CircleShape)
                        .background(MaterialTheme.colorScheme.primaryContainer),
                    contentAlignment = Alignment.Center,
                ) {
                    Icon(
                        imageVector = Icons.Outlined.SmartToy,
                        contentDescription = null,
                        tint = MaterialTheme.colorScheme.primary,
                        modifier = Modifier.size(22.dp),
                    )
                }
                Spacer(modifier = Modifier.width(12.dp))
                Column(modifier = Modifier.weight(1f)) {
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Text(
                            text = state.config.botHandle.ifBlank { "@MediaFetchBot" },
                            style = MaterialTheme.typography.titleMedium,
                            color = MaterialTheme.colorScheme.onSurface,
                        )
                        StatusPill(
                            text = "Preview",
                            containerColor = AmberContainer,
                            contentColor = AmberQuota,
                        )
                    }
                    Text(
                        text = "Quota: ${state.remainingToday}/${state.config.dailyLimit} left • Cap ${state.config.maxFileSizeMb.toInt()} MB",
                        style = MaterialTheme.typography.bodyMedium.copy(fontSize = 12.sp),
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                StudioActionIconButton(
                    icon = Icons.Outlined.Refresh,
                    contentDescription = "Reset preview chat",
                    testTag = "reset_preview_button",
                    onClick = onResetChat,
                )
            }
        }

        // Messages List
        LazyColumn(
            state = listState,
            modifier = Modifier
                .weight(1f)
                .fillMaxWidth(),
            contentPadding = PaddingValues(horizontal = 12.dp, vertical = 12.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            items(state.messages, key = { it.id }) { msg ->
                ChatBubbleRow(
                    msg = msg,
                    onQualityClick = { q -> onQualityClick(msg.id, q) },
                    onCancelClick = { onCancelClick(msg.id) },
                )
            }
        }

        // Quick-tap platform & command chips
        Surface(
            color = MaterialTheme.colorScheme.surface,
            modifier = Modifier
                .fillMaxWidth()
                .border(width = 0.5.dp, color = MaterialTheme.colorScheme.outline),
        ) {
            Column(modifier = Modifier.fillMaxWidth()) {
                LazyRow(
                    contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    item {
                        QuickChip(label = "/start", testTag = "chip_cmd_start", onClick = onStartCmd)
                    }
                    items(MediaScenario.entries) { scenario ->
                        QuickChip(
                            label = scenario.label,
                            testTag = "chip_scenario_${scenario.name.lowercase()}",
                            isErrorChip = scenario.errorText != null,
                            onClick = { onScenarioClick(scenario) },
                        )
                    }
                    item {
                        QuickChip(label = "/quota", testTag = "chip_cmd_quota", onClick = onQuotaCmd)
                    }
                    item {
                        QuickChip(label = "/admin", testTag = "chip_cmd_admin", onClick = onAdminCmd)
                    }
                }

                // Message Input Composer
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(start = 12.dp, end = 12.dp, bottom = 10.dp, top = 2.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    OutlinedTextField(
                        value = state.previewInput,
                        onValueChange = onInputChange,
                        placeholder = { Text("Paste link or /command...") },
                        singleLine = true,
                        keyboardOptions = KeyboardOptions(imeAction = ImeAction.Send),
                        keyboardActions = KeyboardActions(onSend = { onSubmitText() }),
                        shape = RoundedCornerShape(24.dp),
                        colors = OutlinedTextFieldDefaults.colors(
                            focusedBorderColor = MaterialTheme.colorScheme.primary,
                            unfocusedBorderColor = MaterialTheme.colorScheme.outline,
                            focusedContainerColor = MaterialTheme.colorScheme.background,
                            unfocusedContainerColor = MaterialTheme.colorScheme.background,
                        ),
                        modifier = Modifier
                            .weight(1f)
                            .testTag("preview_url_input"),
                    )
                    FilledIconButton(
                        onClick = onSubmitText,
                        colors = IconButtonDefaults.filledIconButtonColors(
                            containerColor = TelegramSky,
                            contentColor = MaterialTheme.colorScheme.onPrimary,
                        ),
                        modifier = Modifier
                            .size(48.dp)
                            .testTag("preview_send_button"),
                    ) {
                        Icon(
                            imageVector = Icons.AutoMirrored.Filled.Send,
                            contentDescription = "Send message",
                            modifier = Modifier.size(20.dp),
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun QuickChip(
    label: String,
    testTag: String,
    isErrorChip: Boolean = false,
    onClick: () -> Unit,
) {
    AssistChip(
        onClick = onClick,
        label = {
            Text(
                text = label,
                style = MaterialTheme.typography.labelLarge.copy(fontSize = 12.sp),
                maxLines = 1,
            )
        },
        colors = AssistChipDefaults.assistChipColors(
            containerColor = if (isErrorChip) CoralContainer else MaterialTheme.colorScheme.surfaceVariant,
            labelColor = if (isErrorChip) CoralError else MaterialTheme.colorScheme.onSurface,
        ),
        border = AssistChipDefaults.assistChipBorder(
            enabled = true,
            borderColor = if (isErrorChip) CoralError.copy(alpha = 0.4f) else MaterialTheme.colorScheme.outline,
        ),
        modifier = Modifier.testTag(testTag),
    )
}

@Composable
private fun ChatBubbleRow(
    msg: ChatMessage,
    onQualityClick: (QualityOption) -> Unit,
    onCancelClick: () -> Unit,
) {
    val isUser = msg.sender == MessageSender.USER
    val bubbleColor = when {
        isUser -> UserBubble
        msg.isError -> CoralContainer
        msg.isSuccess -> MintContainer
        else -> BotBubble
    }
    val bubbleShape = if (isUser) {
        RoundedCornerShape(topStart = 16.dp, topEnd = 4.dp, bottomStart = 16.dp, bottomEnd = 16.dp)
    } else {
        RoundedCornerShape(topStart = 4.dp, topEnd = 16.dp, bottomStart = 16.dp, bottomEnd = 16.dp)
    }

    Box(
        modifier = Modifier.fillMaxWidth(),
        contentAlignment = if (isUser) Alignment.CenterEnd else Alignment.CenterStart,
    ) {
        Column(
            modifier = Modifier.widthIn(max = 320.dp),
            horizontalAlignment = if (isUser) Alignment.End else Alignment.Start,
        ) {
            Surface(
                color = bubbleColor,
                shape = bubbleShape,
                modifier = Modifier.border(
                    width = 1.dp,
                    color = when {
                        msg.isError -> CoralError.copy(alpha = 0.4f)
                        msg.isSuccess -> MintOnline.copy(alpha = 0.4f)
                        else -> MaterialTheme.colorScheme.outline.copy(alpha = 0.55f)
                    },
                    shape = bubbleShape,
                ),
            ) {
                Column(modifier = Modifier.padding(horizontal = 12.dp, vertical = 9.dp)) {
                    if (msg.header != null) {
                        Row(
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(6.dp),
                        ) {
                            if (msg.isError) {
                                Icon(
                                    Icons.Outlined.ErrorOutline,
                                    contentDescription = null,
                                    tint = CoralError,
                                    modifier = Modifier.size(16.dp),
                                )
                            } else if (msg.isSuccess) {
                                Icon(
                                    Icons.Outlined.CheckCircle,
                                    contentDescription = null,
                                    tint = MintOnline,
                                    modifier = Modifier.size(16.dp),
                                )
                            }
                            Text(
                                text = msg.header,
                                style = MaterialTheme.typography.titleMedium,
                                color = when {
                                    msg.isError -> CoralError
                                    msg.isSuccess -> MintOnline
                                    else -> MaterialTheme.colorScheme.onSurface
                                },
                            )
                        }
                        Spacer(modifier = Modifier.height(4.dp))
                    }

                    if (msg.mediaBadge != null) {
                        Surface(
                            color = MaterialTheme.colorScheme.background.copy(alpha = 0.5f),
                            shape = RoundedCornerShape(8.dp),
                            modifier = Modifier.padding(vertical = 4.dp),
                        ) {
                            Row(
                                modifier = Modifier.padding(horizontal = 10.dp, vertical = 6.dp),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(8.dp),
                            ) {
                                Icon(
                                    imageVector = when {
                                        msg.mediaBadge.contains("MP3") -> Icons.Outlined.AudioFile
                                        msg.mediaBadge.contains("photos") -> Icons.Outlined.Collections
                                        else -> Icons.Outlined.VideoLibrary
                                    },
                                    contentDescription = null,
                                    tint = MintOnline,
                                    modifier = Modifier.size(18.dp),
                                )
                                Text(
                                    text = msg.mediaBadge,
                                    style = MaterialTheme.typography.labelSmall.copy(
                                        fontFamily = JetBrainsMonoFontFamily,
                                        color = MaterialTheme.colorScheme.onSurface,
                                    ),
                                )
                            }
                        }
                    }

                    if (msg.text.isNotBlank()) {
                        Text(
                            text = msg.text,
                            style = MaterialTheme.typography.bodyMedium.copy(fontSize = 13.5.sp),
                            color = MaterialTheme.colorScheme.onSurface,
                        )
                    }

                    // Live progress bar
                    if (msg.progressPercent != null) {
                        val animatedProgress by animateFloatAsState(
                            targetValue = msg.progressPercent / 100f,
                            animationSpec = spring(),
                            label = "download_progress",
                        )
                        Spacer(modifier = Modifier.height(8.dp))
                        LinearProgressIndicator(
                            progress = { animatedProgress },
                            color = TelegramSky,
                            trackColor = MaterialTheme.colorScheme.background,
                            modifier = Modifier
                                .fillMaxWidth()
                                .height(6.dp)
                                .clip(RoundedCornerShape(3.dp)),
                        )
                        Spacer(modifier = Modifier.height(4.dp))
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.SpaceBetween,
                        ) {
                            Text(
                                text = msg.progressDetail.orEmpty(),
                                style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                            Text(
                                text = "${msg.progressPercent}%",
                                style = MaterialTheme.typography.labelSmall.copy(
                                    fontFamily = JetBrainsMonoFontFamily,
                                    fontWeight = FontWeight.Medium,
                                ),
                                color = TelegramSky,
                            )
                        }
                    }

                    Spacer(modifier = Modifier.height(4.dp))
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(
                            text = msg.subMeta.orEmpty(),
                            style = MaterialTheme.typography.labelMedium.copy(fontSize = 10.5.sp),
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                        Spacer(modifier = Modifier.width(10.dp))
                        Text(
                            text = msg.timestamp,
                            style = MaterialTheme.typography.labelMedium.copy(fontSize = 10.sp),
                            color = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.8f),
                        )
                    }
                }
            }

            // Inline Telegram Keyboard buttons
            if (msg.showQualityButtons && !msg.buttonsConsumed) {
                Spacer(modifier = Modifier.height(6.dp))
                InlineQualityKeyboard(
                    isCarousel = msg.isCarousel,
                    carouselCount = msg.carouselCount,
                    onSelect = onQualityClick,
                    onCancel = onCancelClick,
                )
            }
        }
    }
}

@Composable
private fun InlineQualityKeyboard(
    isCarousel: Boolean,
    carouselCount: Int,
    onSelect: (QualityOption) -> Unit,
    onCancel: () -> Unit,
) {
    Column(
        modifier = Modifier.widthIn(max = 310.dp),
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        if (isCarousel) {
            InlineKeyboardButtonItem(
                label = "Download All ($carouselCount items)",
                testTag = "inline_btn_carousel",
                onClick = { onSelect(QualityOption.CAROUSEL) },
                modifier = Modifier.fillMaxWidth(),
            )
        } else {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                listOf(QualityOption.BEST, QualityOption.Q1080, QualityOption.Q720).forEach { opt ->
                    InlineKeyboardButtonItem(
                        label = opt.label,
                        testTag = "inline_btn_${opt.code}",
                        onClick = { onSelect(opt) },
                        modifier = Modifier.weight(1f),
                    )
                }
            }
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                listOf(QualityOption.Q480, QualityOption.Q360, QualityOption.AUDIO).forEach { opt ->
                    InlineKeyboardButtonItem(
                        label = opt.label,
                        testTag = "inline_btn_${opt.code}",
                        onClick = { onSelect(opt) },
                        modifier = Modifier.weight(1f),
                    )
                }
            }
        }
        OutlinedButton(
            onClick = onCancel,
            shape = RoundedCornerShape(10.dp),
            colors = ButtonDefaults.outlinedButtonColors(
                containerColor = MaterialTheme.colorScheme.surface.copy(alpha = 0.85f),
                contentColor = MaterialTheme.colorScheme.onSurfaceVariant,
            ),
            contentPadding = PaddingValues(horizontal = 8.dp, vertical = 0.dp),
            modifier = Modifier
                .fillMaxWidth()
                .testTag("inline_btn_cancel"),
        ) {
            Icon(Icons.Outlined.Close, contentDescription = null, modifier = Modifier.size(14.dp))
            Spacer(modifier = Modifier.width(4.dp))
            Text("Cancel", style = MaterialTheme.typography.labelLarge)
        }
    }
}

@Composable
private fun InlineKeyboardButtonItem(
    label: String,
    testTag: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
) {
    OutlinedButton(
        onClick = onClick,
        shape = RoundedCornerShape(10.dp),
        colors = ButtonDefaults.outlinedButtonColors(
            containerColor = MaterialTheme.colorScheme.primaryContainer.copy(alpha = 0.55f),
            contentColor = MaterialTheme.colorScheme.onPrimaryContainer,
        ),
        contentPadding = PaddingValues(horizontal = 4.dp, vertical = 0.dp),
        modifier = modifier.testTag(testTag),
    ) {
        Text(
            text = label,
            style = MaterialTheme.typography.labelLarge.copy(fontSize = 12.sp),
            maxLines = 1,
        )
    }
}
