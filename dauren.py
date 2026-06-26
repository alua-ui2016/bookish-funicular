import csv
import logging
import os
import re
import sys
import time
from datetime import datetime

from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

# ── Настройки ─────────────────────────────────────────────────────────────────
INPUT_FILE = "debtors_input.csv"  # входной файл: одна колонка "iin"
OUTPUT_FILE = "debtors_result.csv"  # выходной файл с результатами
PROGRESS_FILE = "debtors_progress.txt"  # файл прогресса (для возобновления)
LOG_FILE = "debtors_log.txt"  # лог ошибок

DELAY_BETWEEN = 3.0  # секунд между запросами (не ставить меньше 2.5 — reCAPTCHA)
WAIT_RESULT = 4.0  # секунд ожидания ответа от сайта
RETRY_COUNT = 2  # сколько раз повторять при ошибке
URL = "https://aisoip.adilet.gov.kz/debtors"
# ──────────────────────────────────────────────────────────────────────────────

logging.basicConfig(
    filename=LOG_FILE,
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    encoding="utf-8",
)


def grade(debts: int) -> str:
    """Градация перспективности подачи в суд."""
    if debts == 0:
        return "Не в реестре"
    elif debts <= 2:
        return "Перспективно"
    elif debts <= 5:
        return "Средняя перспектива"
    elif debts <= 9:
        return "Низкая перспектива"
    else:
        return "Бесперспективно"


def load_iins(path: str) -> list[str]:
    """Загружает список ИИН из CSV или TXT файла."""
    iins = []
    ext = os.path.splitext(path)[1].lower()
    with open(path, newline="", encoding="utf-8-sig") as f:
        if ext == ".csv":
            reader = csv.DictReader(f)
            for row in reader:
                # берём первую колонку независимо от названия заголовка
                iin = list(row.values())[0].strip()
                if iin:
                    iins.append(iin)
        else:  # .txt — один ИИН на строку
            for line in f:
                iin = line.strip()
                if iin:
                    iins.append(iin)
    return iins


def load_progress() -> int:
    """Возвращает индекс (0-based) с которого продолжать работу."""
    if os.path.exists(PROGRESS_FILE):
        with open(PROGRESS_FILE) as f:
            try:
                return int(f.read().strip())
            except ValueError:
                return 0
    return 0


def save_progress(index: int):
    with open(PROGRESS_FILE, "w") as f:
        f.write(str(index))


def get_debt_count(driver) -> int:
    """Считывает общее количество производств из пагинации."""
    try:
        body_text = driver.find_element(By.TAG_NAME, "body").text
        match = re.search(r"\d+-\d+\s+из\s+(\d+)", body_text)
        if match:
            return int(match.group(1))
    except Exception:
        pass
    return 0  # Не найден в реестре


def search_one_iin(driver, wait, iin: str) -> int:
    """Вводит ИИН, нажимает НАЙТИ, возвращает кол-во долгов."""
    iin_input = wait.until(
        EC.presence_of_element_located((By.CSS_SELECTOR, "input.v-field__input"))
    )
    # Очистить и ввести через JS (обход Vue-реактивности)
    driver.execute_script(
        """
        var setter = Object.getOwnPropertyDescriptor(
            window.HTMLInputElement.prototype, 'value').set;
        setter.call(arguments[0], arguments[1]);
        arguments[0].dispatchEvent(new Event('input',  {bubbles:true}));
        arguments[0].dispatchEvent(new Event('change', {bubbles:true}));
        """,
        iin_input,
        iin,
    )
    time.sleep(0.4)
    btn = driver.find_element(By.CSS_SELECTOR, "button[type='submit'].bg-button")
    driver.execute_script("arguments[0].click();", btn)
    time.sleep(WAIT_RESULT)
    return get_debt_count(driver)


def switch_to_russian(driver):
    """Переключает сайт на русский язык через меню глобуса."""
    try:
        # Кликаем на кнопку глобуса (иконка mdi-web)
        lang_btn = WebDriverWait(driver, 5).until(
            EC.element_to_be_clickable(
                (By.CSS_SELECTOR, "button.v-btn--icon i.mdi-web")
            )
        )
        lang_btn.click()
        time.sleep(0.5)
        # Ждём появления выпадашки и кликаем "Русский язык"
        ru_option = WebDriverWait(driver, 5).until(
            EC.element_to_be_clickable(
                (By.XPATH, "//*[contains(text(), 'Русский язык')]")
            )
        )
        ru_option.click()
        time.sleep(1)
        print("🌐 Язык переключён на русский")
    except Exception as e:
        print(f"⚠️  Не удалось переключить язык: {e}")


def init_driver() -> webdriver.Chrome:
    options = webdriver.ChromeOptions()
    options.add_argument("--window-size=1400,900")
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_experimental_option("excludeSwitches", ["enable-automation"])
    # options.add_argument("--headless=new")  # раскомментить для фона
    driver = webdriver.Chrome(options=options)
    driver.get(URL)
    time.sleep(4)  # ждём загрузку reCAPTCHA
    switch_to_russian(driver)
    return driver


def init_output_file(path: str, append: bool):
    """Создаёт CSV с заголовком, если файл новый."""
    if not append or not os.path.exists(path):
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            writer.writerow(["iin", "debts", "grade", "checked_at", "error"])


def append_result(path: str, row: dict):
    """Дописывает одну строку в CSV (не теряет данные при падении)."""
    with open(path, "a", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(
            f, fieldnames=["iin", "debts", "grade", "checked_at", "error"]
        )
        writer.writerow(row)


def main():
    if not os.path.exists(INPUT_FILE):
        print(f"❌ Файл '{INPUT_FILE}' не найден.")
        print(f"   Создайте файл с колонкой 'iin' (по одному ИИН на строку).")
        sys.exit(1)

    iins = load_iins(INPUT_FILE)
    total = len(iins)
    print(f"📋 Загружено ИИН: {total}")

    start_index = load_progress()
    resuming = start_index > 0
    if resuming:
        print(f"▶️  Возобновление с позиции {start_index + 1} / {total}")

    init_output_file(OUTPUT_FILE, append=resuming)

    driver = init_driver()
    wait = WebDriverWait(driver, 15)

    try:
        for i in range(start_index, total):
            iin = iins[i].strip()
            num = i + 1
            debts = -1
            error = ""

            for attempt in range(1, RETRY_COUNT + 2):
                try:
                    debts = search_one_iin(driver, wait, iin)
                    break
                except Exception as e:
                    error = str(e)
                    logging.warning(f"ИИН {iin} | попытка {attempt} | {e}")
                    if attempt <= RETRY_COUNT:
                        print(f"  ⚠️  Ошибка, повтор {attempt}...")
                        # Попробовать перезагрузить страницу
                        try:
                            driver.get(URL)
                            time.sleep(4)
                        except Exception:
                            pass
                    else:
                        debts = -1

            g = grade(debts) if debts >= 0 else "Ошибка проверки"
            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

            row = {
                "iin": iin,
                "debts": debts,
                "grade": g,
                "checked_at": now,
                "error": error,
            }
            append_result(OUTPUT_FILE, row)
            save_progress(i + 1)

            status = (
                "✅"
                if debts == 0
                else (
                    "🟢"
                    if debts <= 2
                    else ("🟡" if debts <= 5 else ("🟠" if debts <= 9 else "🔴"))
                )
            )
            print(f"[{num:>5}/{total}] {iin} → {debts:>3} долг(ов) | {g} {status}")

            time.sleep(DELAY_BETWEEN)

    except KeyboardInterrupt:
        print("\n⏸  Остановлено вручную. Прогресс сохранён.")
        print(f"   Запустите скрипт повторно — продолжит с {start_index + 1}")

    finally:
        driver.quit()

    # Сбросить прогресс после успешного завершения
    if os.path.exists(PROGRESS_FILE):
        os.remove(PROGRESS_FILE)
    print(f"\n✅ Готово! Результаты: {OUTPUT_FILE}")


if __name__ == "__main__":
    main()
