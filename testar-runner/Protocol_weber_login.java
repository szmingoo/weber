import java.io.IOException;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.Base64;
import java.util.List;
import java.util.Locale;

import org.openqa.selenium.By;
import org.openqa.selenium.Keys;
import org.openqa.selenium.SearchContext;
import org.openqa.selenium.StaleElementReferenceException;
import org.openqa.selenium.TimeoutException;
import org.openqa.selenium.WebDriverException;
import org.openqa.selenium.WebElement;
import org.openqa.selenium.remote.RemoteWebDriver;
import org.openqa.selenium.support.ui.WebDriverWait;
import org.testar.monkey.alayer.SUT;
import org.testar.monkey.alayer.exceptions.SystemStartException;
import org.testar.monkey.alayer.webdriver.WdDriver;

public class Protocol_weber_login extends Protocol_webdriver_generic {
    private static final By PASSWORD = By.cssSelector("input[type='password']");
    private static final By ACCOUNT = By.cssSelector(
        "input[autocomplete='username'], input[type='email'], input[name*='user' i], "
        + "input[id*='user' i], input[name*='account' i], input[name*='login' i], input[type='tel']"
    );
    private static final By TEXT_INPUT = By.cssSelector("input[type='text'], input:not([type])");
    private static final By SUBMIT = By.cssSelector("button[type='submit'], input[type='submit']");
    private static final By ONE_TIME_CODE = By.cssSelector("input[autocomplete='one-time-code']");

    @Override
    protected SUT startSystem() throws SystemStartException {
        String[] login = readLogin();
        SUT system = super.startSystem();
        try {
            signIn(WdDriver.getRemoteWebDriver(), URI.create(login[0]), login[1], login[2], login[3]);
        } catch (WebDriverException | IllegalArgumentException failure) {
            // Selenium exceptions can contain command parameters, including typed text.
            throw abort("login-failed");
        }
        System.out.println("WEBER_LOGIN=ok");
        return system;
    }

    private static String[] readLogin() {
        Path path = Path.of(System.getenv("WEBER_TESTAR_LOGIN_FILE"));
        try {
            List<String> lines = Files.readAllLines(path, StandardCharsets.US_ASCII);
            if (lines.size() != 4) {
                throw abort("login-failed");
            }
            return lines.stream()
                .map(line -> new String(Base64.getDecoder().decode(line), StandardCharsets.UTF_8))
                .toArray(String[]::new);
        } catch (IOException | IllegalArgumentException failure) {
            throw abort("login-failed");
        } finally {
            try {
                Files.deleteIfExists(path);
            } catch (IOException failure) {
                throw abort("login-failed");
            }
        }
    }

    private static void signIn(RemoteWebDriver driver, URI start, String loginUrl, String user, String secret) {
        if (!loginUrl.isEmpty()) {
            driver.get(loginUrl);
        }
        checkOrigin(start, URI.create(driver.getCurrentUrl()));
        WebDriverWait wait = new WebDriverWait(driver, Duration.ofSeconds(15));
        wait.ignoring(StaleElementReferenceException.class);

        WebElement password;
        try {
            password = wait.until(browser -> visible(browser, PASSWORD));
        } catch (TimeoutException failure) {
            checkOrigin(start, URI.create(driver.getCurrentUrl()));
            throw abort("login-form");
        }
        URI loginPage = URI.create(driver.getCurrentUrl());
        checkOrigin(start, loginPage);
        WebElement form = password.findElements(By.xpath("ancestor::form[1]")).stream().findFirst().orElse(null);
        SearchContext scope = form == null ? driver : form;
        WebElement account = visible(scope, ACCOUNT);
        if (account == null) {
            account = visible(scope, TEXT_INPUT);
        }
        if (account == null || account.equals(password)) {
            throw abort("login-form");
        }
        WebElement submit = visible(scope, SUBMIT);
        if (submit == null) {
            submit = scope.findElements(By.cssSelector("button")).stream()
                .filter(button -> button.isDisplayed() && button.isEnabled())
                .filter(button -> button.getText().toLowerCase(Locale.ROOT).replaceAll("\\s+", "")
                    .matches("登录|登入|signin|login"))
                .findFirst().orElse(null);
        }
        if (form != null) {
            String action = form.getDomAttribute("action");
            String method = form.getDomAttribute("method");
            if ("get".equalsIgnoreCase(method) || (method == null && action != null && !action.isBlank())) {
                throw abort("login-form");
            }
            checkFormAction(start, loginPage, action);
        }
        if (submit != null) {
            if ("get".equalsIgnoreCase(submit.getDomAttribute("formmethod"))) {
                throw abort("login-form");
            }
            checkFormAction(start, loginPage, submit.getDomAttribute("formaction"));
        }
        account.clear();
        account.sendKeys(user);
        password.clear();
        password.sendKeys(secret);
        if (submit == null) {
            password.sendKeys(Keys.ENTER);
        } else {
            submit.click();
        }
        waitForSignedIn(driver, wait, start);
        // Preserve the original starting page when it redirected to a distinct login page.
        if (!loginPage.equals(start) && !start.toString().equals(driver.getCurrentUrl())) {
            driver.get(start.toString());
            waitForSignedIn(driver, wait, start);
        }
    }

    private static void waitForSignedIn(RemoteWebDriver driver, WebDriverWait wait, URI start) {
        long[] clearSince = {0};
        wait.until(browser -> {
            checkOrigin(start, URI.create(browser.getCurrentUrl()));
            if (hasDisplayed(browser, PASSWORD) || hasDisplayed(browser, ONE_TIME_CODE)
                || !Boolean.TRUE.equals(driver.executeScript(
                        "const status = performance.getEntriesByType('navigation')[0]?.responseStatus;"
                        + "return document.readyState === 'complete' && !(status >= 400);"))) {
                clearSince[0] = 0;
                return false;
            }
            long now = System.nanoTime();
            if (clearSince[0] == 0) {
                clearSince[0] = now;
            }
            return now - clearSince[0] >= Duration.ofSeconds(1).toNanos();
        });
    }

    private static WebElement visible(SearchContext scope, By locator) {
        return scope.findElements(locator).stream()
            .filter(element -> element.isDisplayed() && element.isEnabled()).findFirst().orElse(null);
    }

    private static boolean hasDisplayed(SearchContext scope, By locator) {
        return scope.findElements(locator).stream().anyMatch(WebElement::isDisplayed);
    }

    private static void checkFormAction(URI start, URI page, String action) {
        if (action != null && !action.isBlank()) {
            checkOrigin(start, page.resolve(action));
        }
    }

    private static void checkOrigin(URI start, URI current) {
        if (start.getHost() == null || !start.getScheme().equalsIgnoreCase(current.getScheme())
            || !start.getHost().equalsIgnoreCase(current.getHost())
            || port(start) != port(current)) {
            throw abort("login-origin");
        }
    }

    private static int port(URI uri) {
        return uri.getPort() < 0 ? ("https".equalsIgnoreCase(uri.getScheme()) ? 443 : 80) : uri.getPort();
    }

    private static SystemStartException abort(String reason) {
        System.err.println("WEBER_LOGIN=" + reason);
        return new SystemStartException("Weber login could not complete");
    }
}
