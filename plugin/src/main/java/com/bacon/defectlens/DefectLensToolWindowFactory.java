package com.bacon.defectlens;

import com.intellij.ide.plugins.IdeaPluginDescriptor;
import com.intellij.ide.plugins.PluginManagerCore;
import com.intellij.openapi.extensions.PluginId;
import com.intellij.openapi.project.Project;
import com.intellij.openapi.wm.ToolWindow;
import com.intellij.openapi.wm.ToolWindowFactory;
import com.intellij.ui.content.Content;
import com.intellij.ui.content.ContentFactory;
import com.intellij.ui.jcef.JBCefBrowser;
import org.cef.browser.CefBrowser;
import org.cef.handler.CefKeyboardHandler;
import org.cef.handler.CefKeyboardHandlerAdapter;
import org.cef.misc.BoolRef;

import java.awt.Component;
import java.awt.KeyboardFocusManager;
import java.awt.KeyEventDispatcher;
import java.io.IOException;
import java.io.BufferedReader;
import java.io.BufferedWriter;
import java.net.HttpURLConnection;
import java.net.ServerSocket;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.nio.file.StandardOpenOption;
import java.time.LocalDateTime;
import java.time.format.DateTimeFormatter;
import java.awt.event.KeyEvent;

/** DevEco Tool Window adapter for the bundled React frontend. */
public final class DefectLensToolWindowFactory implements ToolWindowFactory {
    private static final int CEF_EVENTFLAG_CONTROL_DOWN = 1 << 2;
    private static final String SELECT_ALL_SCRIPT = "(function(){var e=document.activeElement;if(!e)return;try{e.focus();}catch(_){}if(typeof e.setSelectionRange==='function'&&typeof e.value==='string'){e.setSelectionRange(0,e.value.length,'forward');return;}if(typeof e.select==='function'){e.select();return;}if(e.isContentEditable){var s=window.getSelection(),r=document.createRange();r.selectNodeContents(e);s.removeAllRanges();s.addRange(r);}})();";
    private Process backendProcess;
    private BufferedWriter backendLogWriter;
    private KeyEventDispatcher selectAllDispatcher;

    public DefectLensToolWindowFactory() {
        Runtime.getRuntime().addShutdownHook(new Thread(this::stopLocalBackend, "defect-lens-python-shutdown"));
    }

    @Override
    public void createToolWindowContent(Project project, ToolWindow toolWindow) {
        Path pluginRoot = resolvePluginRoot();
        String apiUrl = startLocalBackend(pluginRoot);
        String projectPath = project.getBasePath() == null ? "" : project.getBasePath();
        JBCefBrowser browser = new JBCefBrowser();
        browser.getJBCefClient().addKeyboardHandler(createSelectAllKeyboardHandler(), browser.getCefBrowser());
        installAwtSelectAllHandler(browser);
        String frontendUrl = apiUrl.isEmpty() ? resolveFrontendUrl(pluginRoot) : apiUrl + "/";
        browser.loadURL(appendRuntimeQuery(frontendUrl, apiUrl, projectPath));
        Content content = ContentFactory.getInstance().createContent(browser.getComponent(), "", false);
        // Release the bundled Python process before DevEco replaces the plugin
        // directory during an update. Its OpenSSL DLLs are otherwise locked on Windows.
        content.setDisposer(this::stopLocalBackend);
        toolWindow.getContentManager().addContent(content);
    }

    private static CefKeyboardHandler createSelectAllKeyboardHandler() {
        return new CefKeyboardHandlerAdapter() {
            @Override
            public boolean onPreKeyEvent(CefBrowser browser, CefKeyboardHandler.CefKeyEvent event, BoolRef isKeyboardShortcut) {
                if (event.type != CefKeyboardHandler.CefKeyEvent.EventType.KEYEVENT_RAWKEYDOWN
                        || event.windows_key_code != KeyEvent.VK_A
                        || (event.modifiers & CEF_EVENTFLAG_CONTROL_DOWN) == 0
                        || !event.focus_on_editable_field) {
                    return false;
                }
                browser.executeJavaScript(SELECT_ALL_SCRIPT, browser.getURL(), 0);
                if (isKeyboardShortcut != null) {
                    isKeyboardShortcut.set(true);
                }
                return true;
            }
        };
    }

    private void installAwtSelectAllHandler(JBCefBrowser browser) {
        removeAwtSelectAllHandler();
        Component browserComponent = browser.getComponent();
        CefBrowser cefBrowser = browser.getCefBrowser();
        selectAllDispatcher = event -> {
            if (event.getID() != KeyEvent.KEY_PRESSED
                    || event.getKeyCode() != KeyEvent.VK_A
                    || (!event.isControlDown() && !event.isMetaDown())
                    || event.isAltDown()
                    || !isDescendant(browserComponent, event.getComponent())) {
                return false;
            }
            cefBrowser.executeJavaScript(SELECT_ALL_SCRIPT, cefBrowser.getURL(), 0);
            return true;
        };
        KeyboardFocusManager.getCurrentKeyboardFocusManager().addKeyEventDispatcher(selectAllDispatcher);
    }

    private void removeAwtSelectAllHandler() {
        if (selectAllDispatcher == null) {
            return;
        }
        KeyboardFocusManager.getCurrentKeyboardFocusManager().removeKeyEventDispatcher(selectAllDispatcher);
        selectAllDispatcher = null;
    }

    private static boolean isDescendant(Component ancestor, Component component) {
        for (Component current = component; current != null; current = current.getParent()) {
            if (current == ancestor) {
                return true;
            }
        }
        return false;
    }

    private String startLocalBackend(Path pluginRoot) {
        if (pluginRoot == null) {
            return "";
        }
        Path runtime = pluginRoot.resolve("python-runtime");
        Path python = runtime.resolve("python.exe");
        Path service = pluginRoot.resolve("python-service");
        Path entrypoint = service.resolve("local_server.py");
        Path workingDirectory = service.resolve("ArkTsRepair");
        Path frontend = pluginRoot.resolve("frontend");
        if (!Files.isRegularFile(python) || !Files.isRegularFile(entrypoint)
                || !Files.isRegularFile(frontend.resolve("index.html"))) {
            return "";
        }
        try {
            int port = findFreePort();
            Path logFile = createBackendLogFile();
            backendLogWriter = Files.newBufferedWriter(
                    logFile,
                    StandardCharsets.UTF_8,
                    StandardOpenOption.CREATE,
                    StandardOpenOption.APPEND);
            appendBackendLog("Log file: " + logFile);
            appendBackendLog("Starting Python service: " + entrypoint);
            appendBackendLog("Working directory: " + builderWorkingDirectory(workingDirectory, service));
            appendBackendLog("Loopback port: " + port);
            ProcessBuilder builder = new ProcessBuilder(
                    python.toString(), entrypoint.toString(),
                    "--host", "127.0.0.1",
                    "--port", String.valueOf(port),
                    "--frontend-dir", frontend.toString());
            builder.directory((Files.isDirectory(workingDirectory) ? workingDirectory : service).toFile());
            builder.environment().put("PYTHONUTF8", "1");
            builder.environment().put("PYTHONUNBUFFERED", "1");
            builder.redirectErrorStream(true);
            Process startedProcess = builder.start();
            backendProcess = startedProcess;
            Thread outputDrainer = new Thread(() -> {
                try (BufferedReader reader = startedProcess.inputReader(StandardCharsets.UTF_8)) {
                    String line;
                    while ((line = reader.readLine()) != null) {
                        appendBackendLog(line);
                    }
                    appendBackendLog("Python service exited with code " + startedProcess.exitValue());
                } catch (IOException ignored) {
                    appendBackendLog("Python output reader stopped: " + ignored.getMessage());
                } catch (IllegalThreadStateException ignored) {
                    appendBackendLog("Python service output ended before exit status was available");
                }
            }, "defect-lens-python-output");
            outputDrainer.setDaemon(true);
            outputDrainer.start();
            String apiUrl = "http://127.0.0.1:" + port;
            if (waitForHealth(apiUrl)) {
                appendBackendLog("Python service is healthy");
                return apiUrl;
            }
            appendBackendLog("Python service did not become healthy");
            stopLocalBackend();
        } catch (Exception ignored) {
            appendBackendLog("Failed to start Python service: " + ignored.getMessage());
            stopLocalBackend();
        }
        return "";
    }

    private void stopLocalBackend() {
        removeAwtSelectAllHandler();
        Process process = backendProcess;
        backendProcess = null;
        if (process != null) {
            appendBackendLog("Stopping Python service");
            process.destroy();
            try {
                if (!process.waitFor(750, java.util.concurrent.TimeUnit.MILLISECONDS) && process.isAlive()) {
                    appendBackendLog("Python service did not stop gracefully; forcing termination");
                    process.destroyForcibly();
                    process.waitFor(1500, java.util.concurrent.TimeUnit.MILLISECONDS);
                }
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
            }
        }
        closeBackendLog();
    }

    private static String builderWorkingDirectory(Path workingDirectory, Path service) {
        return (Files.isDirectory(workingDirectory) ? workingDirectory : service).toString();
    }

    private static Path createBackendLogFile() throws IOException {
        String root = System.getenv("LOCALAPPDATA");
        if (root == null || root.isBlank()) {
            root = System.getenv("APPDATA");
        }
        if (root == null || root.isBlank()) {
            root = System.getProperty("user.home");
        }
        Path logDirectory = Paths.get(root).resolve("DefectLens").resolve("logs");
        Files.createDirectories(logDirectory);
        String timestamp = LocalDateTime.now().format(DateTimeFormatter.ofPattern("yyyyMMdd-HHmmss-SSS"));
        return logDirectory.resolve("python-" + timestamp + ".log");
    }

    private synchronized void appendBackendLog(String line) {
        if (backendLogWriter == null) {
            return;
        }
        try {
            backendLogWriter.write(LocalDateTime.now().format(DateTimeFormatter.ISO_LOCAL_DATE_TIME));
            backendLogWriter.write(" ");
            backendLogWriter.write(line == null ? "" : line);
            backendLogWriter.newLine();
            backendLogWriter.flush();
        } catch (IOException ignored) {
            // Logging must never prevent the local service from running.
        }
    }

    private synchronized void closeBackendLog() {
        if (backendLogWriter == null) {
            return;
        }
        try {
            backendLogWriter.close();
        } catch (IOException ignored) {
            // The process is already being stopped.
        } finally {
            backendLogWriter = null;
        }
    }

    private static boolean waitForHealth(String apiUrl) {
        // The bundled Python runtime may spend several seconds importing
        // FastAPI/transformers on a cold start. Keep polling long enough for
        // first launch instead of showing a blank fallback page.
        for (int attempt = 0; attempt < 120; attempt++) {
            try {
                java.net.URL url = new java.net.URL(apiUrl + "/api/health");
                HttpURLConnection connection = (HttpURLConnection) url.openConnection();
                connection.setConnectTimeout(250);
                connection.setReadTimeout(250);
                connection.setRequestMethod("GET");
                int status = connection.getResponseCode();
                connection.disconnect();
                if (status == 200) {
                    return true;
                }
            } catch (Exception ignored) {
                // Uvicorn may still be starting.
            }
            try {
                Thread.sleep(150L);
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
                return false;
            }
        }
        return false;
    }

    private static int findFreePort() throws IOException {
        try (ServerSocket socket = new ServerSocket(0)) {
            socket.setReuseAddress(true);
            return socket.getLocalPort();
        }
    }

    private static String appendRuntimeQuery(String frontendUrl, String apiUrl, String projectPath) {
        if (apiUrl == null || apiUrl.isEmpty()) {
            return frontendUrl;
        }
        String separator = frontendUrl.contains("?") ? "&" : "?";
        return frontendUrl + separator + "api=" + encode(apiUrl) + "&project=" + encode(projectPath);
    }

    private static String encode(String value) {
        return URLEncoder.encode(value == null ? "" : value, StandardCharsets.UTF_8);
    }

    private static Path resolvePluginRoot() {
        IdeaPluginDescriptor descriptor = PluginManagerCore.getPlugin(PluginId.getId("com.bacon.defectlens"));
        if (descriptor != null) {
            Path pluginPath = descriptor.getPluginPath();
            if (Files.isRegularFile(pluginPath.resolve("frontend").resolve("index.html"))) {
                return pluginPath;
            }
        }
        try {
            Path location = Paths.get(DefectLensToolWindowFactory.class
                    .getProtectionDomain().getCodeSource().getLocation().toURI());
            Path candidate = Files.isDirectory(location) ? location : location.getParent();
            // DevEco may load classes from the duplicated root `com/` tree or
            // from lib/defect-lens.jar. Walk up until bundled resources exist.
            for (int depth = 0; candidate != null && depth < 6; depth++, candidate = candidate.getParent()) {
                if (Files.isRegularFile(candidate.resolve("frontend").resolve("index.html"))) {
                    return candidate;
                }
            }
            return null;
        } catch (Exception ignored) {
            return null;
        }
    }

    private static String resolveFrontendUrl(Path pluginRoot) {
        try {
            if (pluginRoot != null) {
                Path bundledIndex = pluginRoot.resolve("frontend").resolve("index.html");
                if (Files.exists(bundledIndex)) {
                    return bundledIndex.toUri().toString();
                }
            }
        } catch (Exception ignored) {
            // Fall through to the local development server.
        }
        return System.getProperty("defectLens.frontendUrl", "http://127.0.0.1:4173/");
    }
}
