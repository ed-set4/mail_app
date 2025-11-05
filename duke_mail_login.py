from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.keys import Keys
from selenium.common.exceptions import StaleElementReferenceException
import time
import argparse
from getpass import getpass
import traceback
import os
from datetime import datetime
from pathlib import Path
import subprocess
import re

# Optional: automatically download and manage ChromeDriver
try:
    from webdriver_manager.chrome import ChromeDriverManager
except Exception:
    ChromeDriverManager = None


def detect_chrome_version():
    """Return the full Chrome version string if Chrome is installed, else None.

    Tries the standard macOS application path. Returns something like
    '142.0.7444.60'.
    """
    chrome_paths = [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
    ]
    for path in chrome_paths:
        try:
            out = subprocess.check_output([path, '--version'], stderr=subprocess.STDOUT, text=True)
            # Expect output like: 'Google Chrome 142.0.7444.60'
            m = re.search(r"(\d+\.\d+\.\d+\.\d+)", out)
            if m:
                return m.group(1)
        except Exception:
            continue
    # fallback: try running 'google-chrome' or 'chromium' from PATH
    for cmd in ("google-chrome", "chrome", "chromium", "chromium-browser"):
        try:
            out = subprocess.check_output([cmd, '--version'], stderr=subprocess.STDOUT, text=True)
            m = re.search(r"(\d+\.\d+\.\d+\.\d+)", out)
            if m:
                return m.group(1)
        except Exception:
            continue
    return None


def login_to_duke_mail(username, password, headless=False, keep_open=True, pause_seconds=0, duo_timeout=15):
    """
    Navigate to Duke email login page and input credentials

    Args:
        username (str): Duke NetID
        password (str): Duke password
    """
    # Set up Chrome options
    chrome_options = Options()
    if headless:
        # Use the new headless mode for modern Chrome
        chrome_options.add_argument('--headless=new')
        # Helpful flags for running headless in CI / headless environments
        chrome_options.add_argument('--disable-gpu')
        chrome_options.add_argument('--no-sandbox')
        chrome_options.add_argument('--disable-dev-shm-usage')
        chrome_options.add_argument('--window-size=1920,1080')

    # Initialize the Chrome driver. If webdriver_manager is available, use it to
    # download a compatible chromedriver automatically. Otherwise, rely on the
    # system PATH or manually installed driver.
    # Note: service.log_path will capture chromedriver stdout/stderr for debugging.
    log_dir = os.environ.get("DUKE_MAIL_LOG_DIR", "./logs")
    Path(log_dir).mkdir(parents=True, exist_ok=True)
    timestamp = datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
    chromedriver_log = os.path.join(log_dir, f"chromedriver-{timestamp}.log")

    if ChromeDriverManager is not None:
        # Try to detect Chrome version and ask webdriver-manager for a matching
        # chromedriver. Passing the full Chrome version helps avoid crashes from
        # version mismatch.
        chrome_ver = detect_chrome_version()
        try:
            if chrome_ver:
                # webdriver-manager expects driver_version argument name
                service_path = ChromeDriverManager(driver_version=chrome_ver).install()
            else:
                service_path = ChromeDriverManager().install()
        except Exception:
            # fallback to default install if requested version isn't available
            service_path = ChromeDriverManager().install()
        service = Service(service_path, log_path=chromedriver_log)
        driver = webdriver.Chrome(service=service, options=chrome_options)
    else:
        service = Service(log_path=chromedriver_log)
        driver = webdriver.Chrome(service=service, options=chrome_options)

    def try_click_element(el):
        try:
            el.click()
            return True
        except Exception:
            try:
                driver.execute_script("arguments[0].click();", el)
                return True
            except Exception:
                return False

    try:
        # Navigate to Duke mail
        print("Navigating to Duke mail...")
        driver.get("http://mail.duke.edu/")

        # Wait for the page to load and find the username field
        print("Waiting for login page to load...")
        wait = WebDriverWait(driver, 10)

        # Wait for and find the username input field
        # Try multiple common selector IDs used by Shibboleth/Duke login pages.
        possible_username_ids = ["j_username", "username", "j_user", "user"]
        username_field = None
        for uid in possible_username_ids:
            try:
                username_field = wait.until(
                    EC.presence_of_element_located((By.ID, uid))
                )
                print(f"Found username field by id='{uid}'")
                break
            except Exception:
                continue
        if username_field is None:
            raise Exception(f"Could not find username input. Tried: {possible_username_ids}")

        # Input username
        print(f"Entering username: {username}")
        username_field.clear()
        username_field.send_keys(username)

        # Remove focus from the username field so the frontend can react (user
        # may press their authenticator). Send TAB to move focus, then wait at
        # least 2 seconds as requested.
        try:
            username_field.send_keys(Keys.TAB)
        except Exception:
            try:
                driver.execute_script("arguments[0].blur();", username_field)
            except Exception:
                pass
        time.sleep(2)

        # Robust Duo selection: poll the document and any iframes for inputs that
        # indicate Duo Push. We search for:
        #  - input[name='duoSelection']
        #  - input[id^='duoPushBox']
        #  - elements with class 'duoPush' that contain an input/label
        # We also accept labels whose text contains 'Duo' or 'Push'. We poll for
        # up to DUO_TIMEOUT seconds (default 15) because the Duo components are
        # often injected dynamically.
        try:
            duo_clicked = False
            # Track the exact element we clicked and the iframe index (if any)
            clicked_element = None
            clicked_frame_idx = None
            start = time.time()
            poll_interval = 0.5

            # Poll the main doc, containers, and iframes for Duo Push options
            while not duo_clicked and (time.time() - start) < duo_timeout:
                # 1) Main document: explicit duo inputs
                try:
                    duo_inputs = driver.find_elements(By.CSS_SELECTOR, "input[name='duoSelection'], input[id^='duoPushBox']")
                    for di in duo_inputs:
                        try:
                            val = (di.get_attribute('value') or '').lower()
                            iid = di.get_attribute('id') or ''
                            if 'push' in val or iid.startswith('duoPushBox'):
                                if try_click_element(di):
                                    clicked_element = di
                                    clicked_frame_idx = None
                                    print(f"Clicked duoSelection input id={iid} value={val}")
                                    duo_clicked = True
                                    break
                                else:
                                    try:
                                        if iid:
                                            lbl = driver.find_element(By.CSS_SELECTOR, f"label[for='{iid}']")
                                            if try_click_element(lbl):
                                                clicked_element = lbl
                                                clicked_frame_idx = None
                                                print(f"Clicked label for {iid}")
                                                duo_clicked = True
                                                break
                                    except Exception:
                                        pass
                        except Exception:
                            continue
                except Exception:
                    pass

                # 2) Containers with class 'duoPush'
                try:
                    duo_containers = driver.find_elements(By.CSS_SELECTOR, ".duoPush")
                    for dc in duo_containers:
                        try:
                            try:
                                inp = dc.find_element(By.CSS_SELECTOR, "input[type='radio'], input[type='checkbox']")
                                if try_click_element(inp):
                                    clicked_element = inp
                                    clicked_frame_idx = None
                                    print("Clicked input inside .duoPush container")
                                    duo_clicked = True
                                    break
                            except Exception:
                                pass
                            try:
                                lbl = dc.find_element(By.TAG_NAME, "label")
                                if try_click_element(lbl):
                                    clicked_element = lbl
                                    clicked_frame_idx = None
                                    print("Clicked label inside .duoPush container")
                                    duo_clicked = True
                                    break
                            except Exception:
                                pass
                        except Exception:
                            continue
                except Exception:
                    pass

                if duo_clicked:
                    break

                # 3) Inspect iframes; run the same checks inside each iframe
                try:
                    iframes = driver.find_elements(By.TAG_NAME, 'iframe')
                    for idx, iframe in enumerate(iframes):
                        try:
                            driver.switch_to.frame(iframe)
                        except Exception:
                            try:
                                driver.switch_to.frame(idx)
                            except Exception:
                                continue

                        try:
                            iframe_inputs = driver.find_elements(By.CSS_SELECTOR, "input[name='duoSelection'], input[id^='duoPushBox']")
                            for di in iframe_inputs:
                                try:
                                    val = (di.get_attribute('value') or '').lower()
                                    iid = di.get_attribute('id') or ''
                                    if 'push' in val or iid.startswith('duoPushBox'):
                                        if try_click_element(di):
                                            clicked_element = di
                                            clicked_frame_idx = idx
                                            print(f"Clicked duoSelection input inside iframe id={iid} value={val}")
                                            duo_clicked = True
                                            break
                                        else:
                                            try:
                                                if iid:
                                                    lbl = driver.find_element(By.CSS_SELECTOR, f"label[for='{iid}']")
                                                    if try_click_element(lbl):
                                                        clicked_element = lbl
                                                        clicked_frame_idx = idx
                                                        print(f"Clicked label for {iid} inside iframe")
                                                        duo_clicked = True
                                                        break
                                            except Exception:
                                                pass
                                except Exception:
                                    continue
                            if duo_clicked:
                                driver.switch_to.default_content()
                                break
                        except Exception:
                            pass

                        try:
                            iframe_labels = driver.find_elements(By.XPATH, "//label[contains(translate(normalize-space(.), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'duo') or contains(translate(normalize-space(.), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'push')]")
                            for lbl in iframe_labels:
                                try:
                                    if try_click_element(lbl):
                                        clicked_element = lbl
                                        clicked_frame_idx = idx
                                        print("Clicked Duo label inside iframe")
                                        duo_clicked = True
                                        break
                                except Exception:
                                    continue
                            if duo_clicked:
                                driver.switch_to.default_content()
                                break
                        except Exception:
                            pass

                        driver.switch_to.default_content()
                        if duo_clicked:
                            break
                except Exception:
                    pass

                # 4) Generic label search in main document
                try:
                    duo_labels = driver.find_elements(By.XPATH, "//label[contains(translate(normalize-space(.), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'duo') or contains(translate(normalize-space(.), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'push')]")
                    for lbl in duo_labels:
                        try:
                            if try_click_element(lbl):
                                clicked_element = lbl
                                clicked_frame_idx = None
                                print("Clicked Duo-related label (generic)")
                                duo_clicked = True
                                break
                        except Exception:
                            continue
                except Exception:
                    pass

                if not duo_clicked:
                    time.sleep(poll_interval)

            if duo_clicked:
                print("Duo Push option selected successfully!")
                print("=" * 60)
                print("WAITING FOR DUO PUSH APPROVAL ON YOUR DEVICE")
                print("A push notification has been sent to your phone.")
                print("Please approve it on your device NOW.")
                print("=" * 60)
                print("")

                # CRITICAL: There is NO WAY to detect on the webpage when the user
                # approves the push on their mobile device. The webpage doesn't change
                # after approval. Therefore, we MUST use a manual fixed wait time to
                # give the user enough time to approve the push on their phone.
                # Typical approval time is ~20 seconds, so we wait 30 seconds to be safe.

                manual_wait_seconds = 30
                print(f"Waiting {manual_wait_seconds} seconds for you to approve the push on your phone...")
                print("")

                for i in range(manual_wait_seconds):
                    remaining = manual_wait_seconds - i
                    if remaining % 5 == 0:
                        print(f"  {remaining} seconds remaining... (please approve the push on your phone)")
                    time.sleep(1)

                print("")
                print("=" * 60)
                print("Wait complete. Assuming Duo Push has been approved.")
                print("Proceeding to password entry...")
                print("=" * 60)
            else:
                print("No Duo Push option found within timeout; continuing.")
        except Exception as ex_duo:
            print(f"Error while attempting to select Duo option: {ex_duo}")

        # Find and input password (try a few common IDs)
        possible_password_ids = ["j_password", "password", "j_pass", "passwd"]
        password_field = None
        for pid in possible_password_ids:
            try:
                password_field = driver.find_element(By.ID, pid)
                print(f"Found password field by id='{pid}'")
                break
            except Exception:
                continue
        if password_field is None:
            raise Exception(f"Could not find password input. Tried: {possible_password_ids}")
        print("Entering password...")
        password_field.clear()
        password_field.send_keys(password)

        # Small pause to ensure the page settles after password entry
        time.sleep(0.5)

        # Now find and click the submit button (id='Submit') using robust
        # fallbacks. This is done after Duo has completed and the password is
        # entered.
        try:
            try:
                submit_btn = driver.find_element(By.ID, 'Submit')
                if try_click_element(submit_btn):
                    print("Clicked the Submit button (id=Submit)")
                else:
                    print("Could not click the Submit button via normal click; trying JS click")
                    try:
                        driver.execute_script("arguments[0].click();", submit_btn)
                        print("Clicked Submit via JS")
                    except Exception as ex_sub:
                        print(f"Failed to click Submit button: {ex_sub}")
            except Exception:
                # Fallback: try generic selector
                submit_btn = driver.find_element(By.CSS_SELECTOR, "button[type='submit']#Submit, button.action#Submit")
                if try_click_element(submit_btn):
                    print("Clicked the Submit button via fallback selector")
        except Exception as ex_submit:
            print(f"Could not locate or click the submit button: {ex_submit}")

        # After submitting, some sites show a "Trust this browser / Continue"
        # prompt (the 'Continue' input with id 'idSIButton9'). Wait a short
        # period and click it if present so the flow continues automatically.
        try:
            try:
                cont_wait = WebDriverWait(driver, 10)
                continue_btn = cont_wait.until(EC.element_to_be_clickable((By.ID, 'idSIButton9')))
                if try_click_element(continue_btn):
                    print("Clicked 'Continue' (trust this browser) button (id=idSIButton9)")
                else:
                    try:
                        driver.execute_script("arguments[0].click();", continue_btn)
                        print("Clicked 'Continue' via JS")
                    except Exception as exc:
                        print(f"Failed to click 'Continue' button via JS: {exc}")
            except Exception:
                # fallback: try to find by other selectors if the explicit wait fails
                found = None
                try:
                    els = driver.find_elements(By.CSS_SELECTOR, "input[id='idSIButton9'], button#idSIButton9")
                    if els:
                        found = els[0]
                except Exception:
                    found = None
                if found:
                    if try_click_element(found):
                        print("Clicked 'Continue' (fallback selector)")
                    else:
                        try:
                            driver.execute_script("arguments[0].click();", found)
                            print("Clicked 'Continue' fallback via JS")
                        except Exception as exf:
                            print(f"Failed to click fallback 'Continue' button: {exf}")
                else:
                    print("No 'Continue' (trust browser) prompt appeared.")
        except Exception as ex_cont:
            print(f"Error while attempting to click 'Continue' button: {ex_cont}")

        # Wait a few seconds to see the result
        time.sleep(3)

        # Optional pause to keep the session alive for inspection
        if pause_seconds and pause_seconds > 0:
            print(f"Pausing for {pause_seconds} seconds so you can inspect the browser...")
            time.sleep(pause_seconds)

        print("Script completed successfully!")

    except Exception as e:
        print(f"An error occurred: {str(e)}")
        # Print full traceback
        traceback.print_exc()

        # Attempt to collect debugging artifacts if the driver is available
        try:
            artifact_base = Path(log_dir) / f"artifacts-{timestamp}"
            artifact_base.mkdir(parents=True, exist_ok=True)

            try:
                # Save screenshot
                screenshot_path = artifact_base / "screenshot.png"
                driver.save_screenshot(str(screenshot_path))
                print(f"Saved screenshot to {screenshot_path}")
            except Exception as ex_s:
                print(f"Could not save screenshot: {ex_s}")

            try:
                # Save page source
                source_path = artifact_base / "page_source.html"
                with open(source_path, "w", encoding="utf-8") as f:
                    f.write(driver.page_source)
                print(f"Saved page source to {source_path}")
            except Exception as ex_p:
                print(f"Could not save page source: {ex_p}")

            try:
                # Dump capabilities
                caps_path = artifact_base / "capabilities.txt"
                with open(caps_path, "w", encoding="utf-8") as f:
                    f.write(str(driver.capabilities))
                print(f"Saved driver capabilities to {caps_path}")
            except Exception as ex_c:
                print(f"Could not save capabilities: {ex_c}")

            print(f"Chromedriver log: {chromedriver_log}")
        except Exception as ex_art:
            print(f"Failed to write debug artifacts: {ex_art}")

    finally:
        # Determine whether to keep the browser open for debugging.
        # Priority: explicit function arg > environment variable (DUKE_MAIL_KEEP_OPEN)
        env_keep = os.environ.get("DUKE_MAIL_KEEP_OPEN", "0") == "1"
        final_keep_open = keep_open or env_keep

        # Per user request, never automatically close the browser from this
        # script. Leave the browser and chromedriver process running so the
        # user can inspect the session manually. If you really need to close
        # it programmatically, call driver.quit() from an interactive
        # Python session or kill the process.
        print("Leaving browser open (the script will NOT call driver.quit()).")
        print(f"Chromedriver log is at: {chromedriver_log}")
        print("When you're done, manually quit Chrome and chromedriver processes or terminate this script.")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Login to Duke Mail (Selenium)")
    parser.add_argument("--username", "-u", help="Duke NetID/username", default=None)
    parser.add_argument("--password", "-p", help="Password (use with caution). If omitted, you will be prompted.")
    parser.add_argument("--headless", action="store_true", help="Run browser in headless mode")
    parser.add_argument("--keep-open", dest="keep_open", action="store_true", help="Keep browser open after script finishes (default)")
    parser.add_argument("--no-keep-open", dest="keep_open", action="store_false", help="Close browser when script finishes")
    parser.set_defaults(keep_open=True)
    parser.add_argument("--pause", dest="pause", type=int, default=0, help="Pause for N seconds after completing actions to keep session alive for inspection")
    parser.add_argument("--duo-timeout", dest="duo_timeout", type=int, default=15, help="Seconds to wait/poll for Duo Push elements to appear")

    args = parser.parse_args()
    username = args.username or input("Enter your Duke NetID: ")
    if args.password:
        password = args.password
    else:
        password = getpass("Enter your password: ")

    login_to_duke_mail(username, password, headless=args.headless, keep_open=args.keep_open, pause_seconds=args.pause, duo_timeout=args.duo_timeout)
