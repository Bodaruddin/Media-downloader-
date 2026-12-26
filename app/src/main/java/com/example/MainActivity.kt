package com.example

import android.graphics.Color
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.SystemBarStyle
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Code
import androidx.compose.material.icons.filled.Forum
import androidx.compose.material.icons.filled.RocketLaunch
import androidx.compose.material.icons.filled.Tune
import androidx.compose.material.icons.outlined.Code
import androidx.compose.material.icons.outlined.Forum
import androidx.compose.material.icons.outlined.RocketLaunch
import androidx.compose.material.icons.outlined.Tune
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.NavigationBarItemDefaults
import androidx.compose.material3.NavigationRail
import androidx.compose.material3.NavigationRailItem
import androidx.compose.material3.NavigationRailItemDefaults
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import com.example.data.StudioTab
import com.example.ui.BotStudioViewModel
import com.example.ui.screens.CodeScreen
import com.example.ui.screens.ConfigScreen
import com.example.ui.screens.DeployScreen
import com.example.ui.screens.PreviewScreen
import com.example.ui.theme.BotForgeTheme
import com.example.ui.theme.TelegramSky

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge(
            statusBarStyle = SystemBarStyle.dark(Color.TRANSPARENT),
            navigationBarStyle = SystemBarStyle.dark(Color.TRANSPARENT),
        )
        setContent {
            BotForgeTheme {
                BotForgeApp()
            }
        }
    }
}

private data class TabMeta(
    val tab: StudioTab,
    val selectedIcon: ImageVector,
    val unselectedIcon: ImageVector,
)

private val studioTabs = listOf(
    TabMeta(StudioTab.CODE, Icons.Filled.Code, Icons.Outlined.Code),
    TabMeta(StudioTab.PREVIEW, Icons.Filled.Forum, Icons.Outlined.Forum),
    TabMeta(StudioTab.CONFIG, Icons.Filled.Tune, Icons.Outlined.Tune),
    TabMeta(StudioTab.DEPLOY, Icons.Filled.RocketLaunch, Icons.Outlined.RocketLaunch),
)

@Composable
fun BotForgeApp(
    viewModel: BotStudioViewModel = viewModel(),
) {
    val state by viewModel.uiState.collectAsStateWithLifecycle()
    val snackbarHostState = remember { SnackbarHostState() }

    LaunchedEffect(state.snackbarEvent) {
        val msg = state.snackbarEvent ?: return@LaunchedEffect
        snackbarHostState.showSnackbar(msg)
        viewModel.clearSnackbar()
    }

    BoxWithConstraints(modifier = Modifier.fillMaxSize()) {
        val useRail = maxWidth >= 600.dp

        Scaffold(
            modifier = Modifier.fillMaxSize(),
            containerColor = MaterialTheme.colorScheme.background,
            contentWindowInsets = WindowInsets.safeDrawing,
            snackbarHost = { SnackbarHost(snackbarHostState) },
            bottomBar = {
                if (!useRail) {
                    NavigationBar(
                        containerColor = MaterialTheme.colorScheme.surface,
                        contentColor = MaterialTheme.colorScheme.onSurface,
                    ) {
                        studioTabs.forEach { meta ->
                            val selected = state.activeTab == meta.tab
                            NavigationBarItem(
                                selected = selected,
                                onClick = { viewModel.selectTab(meta.tab) },
                                icon = {
                                    Icon(
                                        imageVector = if (selected) meta.selectedIcon else meta.unselectedIcon,
                                        contentDescription = meta.tab.label,
                                    )
                                },
                                label = { Text(meta.tab.label) },
                                colors = NavigationBarItemDefaults.colors(
                                    selectedIconColor = TelegramSky,
                                    selectedTextColor = TelegramSky,
                                    indicatorColor = MaterialTheme.colorScheme.primaryContainer,
                                    unselectedIconColor = MaterialTheme.colorScheme.onSurfaceVariant,
                                    unselectedTextColor = MaterialTheme.colorScheme.onSurfaceVariant,
                                ),
                                modifier = Modifier.testTag("nav_tab_${meta.tab.name.lowercase()}"),
                            )
                        }
                    }
                }
            },
        ) { innerPadding ->
            Row(
                modifier = Modifier
                    .fillMaxSize()
                    .padding(innerPadding),
            ) {
                if (useRail) {
                    NavigationRail(
                        containerColor = MaterialTheme.colorScheme.surface,
                        contentColor = MaterialTheme.colorScheme.onSurface,
                    ) {
                        studioTabs.forEach { meta ->
                            val selected = state.activeTab == meta.tab
                            NavigationRailItem(
                                selected = selected,
                                onClick = { viewModel.selectTab(meta.tab) },
                                icon = {
                                    Icon(
                                        imageVector = if (selected) meta.selectedIcon else meta.unselectedIcon,
                                        contentDescription = meta.tab.label,
                                    )
                                },
                                label = { Text(meta.tab.label) },
                                colors = NavigationRailItemDefaults.colors(
                                    selectedIconColor = TelegramSky,
                                    selectedTextColor = TelegramSky,
                                    indicatorColor = MaterialTheme.colorScheme.primaryContainer,
                                    unselectedIconColor = MaterialTheme.colorScheme.onSurfaceVariant,
                                    unselectedTextColor = MaterialTheme.colorScheme.onSurfaceVariant,
                                ),
                                modifier = Modifier.testTag("rail_tab_${meta.tab.name.lowercase()}"),
                            )
                        }
                    }
                }

                Box(modifier = Modifier.weight(1f)) {
                    when (state.activeTab) {
                        StudioTab.CODE -> CodeScreen(
                            state = state,
                            resolveContent = viewModel::resolveFileContent,
                            onSelectFile = viewModel::selectFile,
                            onToggleSearch = viewModel::toggleSearchBar,
                            onSearchChange = viewModel::updateSearchQuery,
                            onToggleLineNumbers = viewModel::toggleLineNumbers,
                            onCopied = viewModel::postSnackbar,
                        )
                        StudioTab.PREVIEW -> PreviewScreen(
                            state = state,
                            onInputChange = viewModel::updatePreviewInput,
                            onSubmitText = viewModel::submitPreviewText,
                            onScenarioClick = viewModel::sendScenario,
                            onStartCmd = viewModel::sendStartCommand,
                            onQuotaCmd = viewModel::sendQuotaCommand,
                            onAdminCmd = viewModel::sendAdminCommand,
                            onQualityClick = viewModel::onQualitySelected,
                            onCancelClick = viewModel::onCancelSelection,
                            onResetChat = viewModel::resetPreviewChat,
                        )
                        StudioTab.CONFIG -> ConfigScreen(
                            state = state,
                            envExport = viewModel::buildEnvExport,
                            onUpdateConfig = viewModel::updateConfig,
                            onResetConfig = viewModel::resetConfig,
                            onCopied = viewModel::postSnackbar,
                        )
                        StudioTab.DEPLOY -> DeployScreen(
                            state = state,
                            getSteps = viewModel::getDeploySteps,
                            onSelectPlatform = viewModel::selectDeployPlatform,
                            onToggleChecklist = viewModel::toggleChecklistItem,
                            onCopied = viewModel::postSnackbar,
                        )
                    }
                }
            }
        }
    }
}
