package com.example.ui.screens

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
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
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material.icons.outlined.Code
import androidx.compose.material.icons.outlined.ContentCopy
import androidx.compose.material.icons.outlined.Description
import androidx.compose.material.icons.outlined.FormatListNumbered
import androidx.compose.material.icons.outlined.Search
import androidx.compose.material.icons.outlined.Share
import androidx.compose.material.icons.outlined.Tune
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilterChipDefaults
import androidx.compose.material3.FilledTonalButton
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.example.data.BotFile
import com.example.data.FileKind
import com.example.ui.StudioUiState
import com.example.ui.SyntaxHighlighter
import com.example.ui.components.StudioActionIconButton
import com.example.ui.components.StudioBrandHeader
import com.example.ui.components.copyToClipboard
import com.example.ui.components.shareTextFile
import com.example.ui.theme.AmberContainer
import com.example.ui.theme.CodeCanvas
import com.example.ui.theme.CodeLineNumber
import com.example.ui.theme.JetBrainsMonoFontFamily

@Composable
fun CodeScreen(
    state: StudioUiState,
    resolveContent: (BotFile) -> String,
    onSelectFile: (String) -> Unit,
    onToggleSearch: () -> Unit,
    onSearchChange: (String) -> Unit,
    onToggleLineNumbers: () -> Unit,
    onCopied: (String) -> Unit,
) {
    val context = LocalContext.current
    val currentFile = state.selectedFile ?: return
    val resolvedCode = remember(currentFile, state.config) {
        resolveContent(currentFile)
    }
    val lines = remember(resolvedCode) { resolvedCode.lines() }
    val sizeKb = remember(resolvedCode) {
        val bytes = resolvedCode.toByteArray().size
        String.format("%.1f KB", bytes / 1024.0)
    }
    val matchCount = remember(lines, state.searchQuery) {
        if (state.searchQuery.isBlank()) 0
        else lines.count { it.contains(state.searchQuery, ignoreCase = true) }
    }
    val horizontalScroll = rememberScrollState()

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(MaterialTheme.colorScheme.background),
    ) {
        StudioBrandHeader(
            title = "BotForge",
            subtitle = "Python Telegram Downloader • PTB v21+",
            badgeText = "yt-dlp",
            trailing = {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    StudioActionIconButton(
                        icon = Icons.Outlined.Search,
                        contentDescription = "Search code",
                        testTag = "code_search_toggle",
                        tint = if (state.showSearchBar) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurfaceVariant,
                        onClick = onToggleSearch,
                    )
                    StudioActionIconButton(
                        icon = Icons.Outlined.FormatListNumbered,
                        contentDescription = "Toggle line numbers",
                        testTag = "toggle_line_numbers",
                        tint = if (state.showLineNumbers) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurfaceVariant,
                        onClick = onToggleLineNumbers,
                    )
                }
            },
        )

        // File selector chips
        LazyRow(
            modifier = Modifier.fillMaxWidth(),
            contentPadding = PaddingValues(horizontal = 16.dp, vertical = 4.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            items(state.files, key = { it.id }) { file ->
                val selected = file.id == currentFile.id
                FilterChip(
                    selected = selected,
                    onClick = { onSelectFile(file.id) },
                    label = {
                        Text(
                            text = file.displayName,
                            style = MaterialTheme.typography.labelLarge.copy(
                                fontFamily = JetBrainsMonoFontFamily,
                                fontSize = 12.sp,
                            ),
                            maxLines = 1,
                        )
                    },
                    leadingIcon = {
                        val icon = when (file.kind) {
                            FileKind.PYTHON -> Icons.Outlined.Code
                            FileKind.ENV -> Icons.Outlined.Tune
                            else -> Icons.Outlined.Description
                        }
                        Icon(
                            imageVector = icon,
                            contentDescription = null,
                            modifier = Modifier.size(16.dp),
                        )
                    },
                    colors = FilterChipDefaults.filterChipColors(
                        selectedContainerColor = MaterialTheme.colorScheme.primaryContainer,
                        selectedLabelColor = MaterialTheme.colorScheme.onPrimaryContainer,
                        selectedLeadingIconColor = MaterialTheme.colorScheme.primary,
                        containerColor = MaterialTheme.colorScheme.surface,
                        labelColor = MaterialTheme.colorScheme.onSurfaceVariant,
                        iconColor = MaterialTheme.colorScheme.onSurfaceVariant,
                    ),
                    border = FilterChipDefaults.filterChipBorder(
                        enabled = true,
                        selected = selected,
                        borderColor = MaterialTheme.colorScheme.outline,
                        selectedBorderColor = MaterialTheme.colorScheme.primary.copy(alpha = 0.6f),
                    ),
                    modifier = Modifier.testTag("file_chip_${file.id}"),
                )
            }
        }

        // Animated search input
        AnimatedVisibility(visible = state.showSearchBar) {
            OutlinedTextField(
                value = state.searchQuery,
                onValueChange = onSearchChange,
                singleLine = true,
                placeholder = { Text("Search inside ${currentFile.displayName}...") },
                leadingIcon = {
                    Icon(Icons.Outlined.Search, contentDescription = null, modifier = Modifier.size(18.dp))
                },
                trailingIcon = {
                    if (state.searchQuery.isNotEmpty()) {
                        IconButton(onClick = { onSearchChange("") }) {
                            Icon(Icons.Outlined.Close, contentDescription = "Clear search", modifier = Modifier.size(18.dp))
                        }
                    }
                },
                supportingText = if (state.searchQuery.isNotBlank()) {
                    { Text("$matchCount matching line(s)") }
                } else null,
                colors = OutlinedTextFieldDefaults.colors(
                    focusedBorderColor = MaterialTheme.colorScheme.primary,
                    unfocusedBorderColor = MaterialTheme.colorScheme.outline,
                    focusedContainerColor = MaterialTheme.colorScheme.surface,
                    unfocusedContainerColor = MaterialTheme.colorScheme.surface,
                ),
                shape = RoundedCornerShape(12.dp),
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 16.dp, vertical = 6.dp)
                    .testTag("code_search_input"),
            )
        }

        // File metadata & Copy / Share bar
        Surface(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 16.dp, vertical = 6.dp)
                .border(1.dp, MaterialTheme.colorScheme.outline, RoundedCornerShape(14.dp)),
            color = MaterialTheme.colorScheme.surface,
            shape = RoundedCornerShape(14.dp),
        ) {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 12.dp, vertical = 8.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text(
                        text = currentFile.summary,
                        style = MaterialTheme.typography.titleMedium,
                        color = MaterialTheme.colorScheme.onSurface,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    Text(
                        text = "${lines.size} lines • $sizeKb" +
                            if (currentFile.id == "env_example" || currentFile.id == "bot_py") " • Synced with Config" else "",
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                Spacer(modifier = Modifier.width(8.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    OutlinedButton(
                        onClick = {
                            shareTextFile(context, currentFile.displayName, resolvedCode)
                        },
                        contentPadding = PaddingValues(horizontal = 12.dp, vertical = 0.dp),
                        modifier = Modifier.testTag("share_code_button"),
                    ) {
                        Icon(
                            imageVector = Icons.Outlined.Share,
                            contentDescription = "Share ${currentFile.displayName}",
                            modifier = Modifier.size(16.dp),
                        )
                    }
                    FilledTonalButton(
                        onClick = {
                            copyToClipboard(context, currentFile.displayName, resolvedCode)
                            onCopied("Copied ${currentFile.displayName} (${lines.size} lines)")
                        },
                        contentPadding = PaddingValues(horizontal = 12.dp, vertical = 0.dp),
                        modifier = Modifier.testTag("copy_active_file_button"),
                    ) {
                        Icon(
                            imageVector = Icons.Outlined.ContentCopy,
                            contentDescription = null,
                            modifier = Modifier.size(16.dp),
                        )
                        Spacer(modifier = Modifier.width(6.dp))
                        Text("Copy", fontWeight = FontWeight.SemiBold)
                    }
                }
            }
        }

        // Syntax-highlighted code canvas
        Box(
            modifier = Modifier
                .weight(1f)
                .fillMaxWidth()
                .padding(horizontal = 16.dp)
                .padding(bottom = 12.dp)
                .clip(RoundedCornerShape(14.dp))
                .background(CodeCanvas)
                .border(1.dp, MaterialTheme.colorScheme.outline, RoundedCornerShape(14.dp)),
        ) {
            LazyColumn(
                modifier = Modifier
                    .fillMaxSize()
                    .horizontalScroll(horizontalScroll),
                contentPadding = PaddingValues(vertical = 10.dp),
            ) {
                itemsIndexed(lines) { index, line ->
                    val isMatch = state.searchQuery.isNotBlank() &&
                        line.contains(state.searchQuery, ignoreCase = true)
                    val highlighted = remember(line, currentFile.kind) {
                        SyntaxHighlighter.highlightLine(line, currentFile.kind)
                    }
                    Row(
                        modifier = Modifier
                            .background(if (isMatch) AmberContainer.copy(alpha = 0.55f) else CodeCanvas)
                            .padding(horizontal = 10.dp, vertical = 1.5.dp),
                        verticalAlignment = Alignment.Top,
                    ) {
                        if (state.showLineNumbers) {
                            Text(
                                text = (index + 1).toString().padStart(3, ' '),
                                style = MaterialTheme.typography.labelSmall.copy(
                                    fontFamily = JetBrainsMonoFontFamily,
                                    fontSize = 11.5.sp,
                                    lineHeight = 17.sp,
                                    color = CodeLineNumber,
                                ),
                                modifier = Modifier.width(34.dp),
                            )
                        }
                        Text(
                            text = highlighted,
                            style = MaterialTheme.typography.labelSmall.copy(
                                fontFamily = JetBrainsMonoFontFamily,
                                fontSize = 11.5.sp,
                                lineHeight = 17.sp,
                            ),
                            softWrap = false,
                        )
                    }
                }
                item {
                    Spacer(modifier = Modifier.height(16.dp))
                    Text(
                        text = "  # ── End of ${currentFile.displayName} • Ready to deploy ──",
                        style = MaterialTheme.typography.labelSmall.copy(
                            color = CodeLineNumber,
                            fontFamily = JetBrainsMonoFontFamily,
                        ),
                        modifier = Modifier.padding(vertical = 10.dp, horizontal = 10.dp),
                    )
                }
            }
        }
    }
}
