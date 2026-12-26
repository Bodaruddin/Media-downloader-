package com.example.ui.theme

import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Shapes
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.unit.dp

private val BotForgeDarkScheme = darkColorScheme(
    primary = TelegramSky,
    onPrimary = Color(0xFF04131E),
    primaryContainer = TelegramSkyDark,
    onPrimaryContainer = Color(0xFFBFE9FF),
    secondary = MintOnline,
    onSecondary = Color(0xFF042118),
    secondaryContainer = MintContainer,
    onSecondaryContainer = Color(0xFFA7F3D0),
    tertiary = AmberQuota,
    onTertiary = Color(0xFF2B1B03),
    tertiaryContainer = AmberContainer,
    onTertiaryContainer = Color(0xFFFDE68A),
    error = CoralError,
    onError = Color(0xFF2E080A),
    errorContainer = CoralContainer,
    onErrorContainer = Color(0xFFFECACA),
    background = MidnightCanvas,
    onBackground = TextPrimary,
    surface = PanelSurface,
    onSurface = TextPrimary,
    surfaceVariant = PanelElevated,
    onSurfaceVariant = TextSecondary,
    surfaceContainerLowest = CodeCanvas,
    surfaceContainerLow = MidnightCanvas,
    surfaceContainer = PanelSurface,
    surfaceContainerHigh = PanelElevated,
    surfaceContainerHighest = Color(0xFF243444),
    outline = PanelHairline,
    outlineVariant = Color(0xFF1D2B38),
)

private val BotForgeShapes = Shapes(
    extraSmall = RoundedCornerShape(6.dp),
    small = RoundedCornerShape(10.dp),
    medium = RoundedCornerShape(14.dp),
    large = RoundedCornerShape(18.dp),
    extraLarge = RoundedCornerShape(24.dp),
)

@Composable
fun BotForgeTheme(content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = BotForgeDarkScheme,
        typography = AppTypography,
        shapes = BotForgeShapes,
        content = content,
    )
}
