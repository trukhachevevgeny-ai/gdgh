#!/usr/bin/env python3
"""ИИ-помощник: чат, управляемый с клавиатуры.
Enter - отправить, F2 - настройки, Ctrl+O - открыть папку, Esc - спрятать."""
import queue
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk

import actions
import attach
import config
import single
import brain
from classifier import Classifier

WIDTH = 470    # как у боковой панели в Windows-версии
TASKBAR = 28   # высота панели задач IceWM
TITLE = 30     # заголовок и рамка окна

NAMES = {"question": "вопрос", "image": "картинка", "presentation": "презентация",
         "app": "приложение/сайт", "system": "команда системе"}


class App:
    def __init__(self, root):
        self.root = root
        self.cfg = config.load()
        self.model = Classifier(config.CONFIG_DIR / "examples.txt")
        self.events = queue.Queue()
        self.brain = brain.Brain(lambda text: self.notes.put(text))
        self.pictures = []   # картинки результатов в чате (чтобы их не удалил сборщик мусора)
        self.thumb_refs = []  # миниатюры вложений
        self.attached = []
        self.notes = queue.Queue()  # сообщения из фонового потока
        self.busy = False
        self.pending = None  # функция, ждущая ответа пользователя

        root.title("ИИ-помощник")
        self.dock()
        root.protocol("WM_DELETE_WINDOW", root.withdraw)  # крестик тоже только прячет
        entry_row = ttk.Frame(root)
        entry_row.pack(side="bottom", fill="x", padx=6, pady=6)
        ttk.Button(entry_row, text="+", width=3, command=self.pick_files).pack(side="left", padx=(0, 4))
        self.entry = ttk.Entry(entry_row, font=("DejaVu Sans", 11))
        self.entry.pack(side="left", fill="x", expand=True)
        # полоса вложений над полем ввода: миниатюра, имя и крестик у каждой картинки
        self.attach_bar = ttk.Frame(root)
        self.attach_bar.pack(side="bottom", fill="x", padx=6, pady=(0, 3))
        self.chat = tk.Text(root, wrap="word", state="disabled", font=("DejaVu Sans", 14))
        self.scroll = tk.Scrollbar(root, command=self.chat.yview)
        self.chat.configure(yscrollcommand=self.scroll.set)
        
        # ВАЖНО: скроллбар пакуем ПЕРВЫМ (справа), а чат ВТОРЫМ (слева)
        self.scroll.pack(side="right", fill="y")
        self.chat.pack(side="left", fill="both", expand=True)

        self.entry.bind("<Return>", self.on_enter)
        self.entry.bind("<Control-v>", self.paste_image)
        self.entry.bind("<Control-Cyrillic_em>", self.paste_image)
        root.bind("<Control-u>", lambda e: self.pick_files() or "break")
        root.bind("<F2>", lambda e: self.settings())
        root.bind("<Control-o>", lambda e: actions.detach(["pcmanfm", str(config.OUTPUT_DIR)]))
        root.bind("<Escape>", self.on_escape)
        root.bind("<Prior>", lambda e: self.chat.yview_scroll(-1, "pages"))
        root.bind("<Next>", lambda e: self.chat.yview_scroll(1, "pages"))
        # Копирование и вставка при русской раскладке
        for key, event in (("Cyrillic_em", "<<Paste>>"), ("Cyrillic_es", "<<Copy>>"),
                           ("Cyrillic_che", "<<Cut>>")):
            root.bind_all(f"<Control-{key}>", lambda e, v=event: e.widget.event_generate(v))

        config.OUTPUT_DIR.mkdir(exist_ok=True)
        actions.cleanup_system()
        self.say("Напишите задачу и нажмите Enter. F2 - ключи API, Ctrl+O - папка с файлами. Картинка: кнопка «+» (Ctrl+U) или Ctrl+V.")
        self.entry.focus_set()
        self.root.after(100, self.poll)

    def dock(self):
        """Панель у правого края, над панелью задач."""
        height = self.root.winfo_screenheight() - TASKBAR - TITLE
        x = self.root.winfo_screenwidth() - WIDTH - 8
        self.root.geometry(f"{WIDTH}x{height}+{x}+0")
        self.root.attributes("-topmost", True)

    def toggle(self):
        if self.root.state() == "normal":
            self.root.withdraw()
        else:
            self.dock()
            self.root.deiconify()
            self.root.lift()
            self.root.focus_force()
            self.entry.focus_set()

    def watch(self, commands):
        while not commands.empty():
            commands.get()
            self.toggle()
        self.root.after(100, self.watch, commands)

    def say(self, text, who="Помощник"):
        self.chat.configure(state="normal")
        self.chat.insert("end", f"{who}: {text}\n\n")
        self.chat.configure(state="disabled")
        self.chat.see("end")

    def show_image(self, path):
        try:
            from PIL import Image, ImageTk
            img = Image.open(path)
            img.thumbnail((WIDTH - 40, 320))
            photo = ImageTk.PhotoImage(img)
        except Exception as e:
            self.say(f"Не удалось показать превью: {e}")
            return
        self.pictures.append(photo)
        self.chat.configure(state="normal")
        self.chat.image_create("end", image=photo)
        self.chat.insert("end", "\n\n")
        self.chat.configure(state="disabled")
        self.chat.see("end")

    def refresh_attachments(self):
        """Показывает вложения отдельной полосой над полем ввода, не в истории чата."""
        for child in self.attach_bar.winfo_children():
            child.destroy()
        self.thumb_refs.clear()
        if not self.attached:
            return
        for path in self.attached:
            try:
                from PIL import Image, ImageTk
                with Image.open(path) as source:
                    img = source.copy()
                img.thumbnail((64, 64))
                photo = ImageTk.PhotoImage(img)
                self.thumb_refs.append(photo)
                tile = ttk.Frame(self.attach_bar)
                tile.pack(side="left", padx=3, pady=2)
                ttk.Label(tile, image=photo).pack()
                ttk.Label(tile, text=Path(path).name[:14]).pack()
                ttk.Button(tile, text="×", width=2,
                           command=lambda p=path: self.remove_attachment(p)).pack()
            except Exception as e:
                self.say(f"Не удалось показать {Path(path).name}: {e}")

    def remove_attachment(self, path):
        self.attached = [p for p in self.attached if p != path]
        self.refresh_attachments()

    def add_file(self, path):
        path = Path(path)
        if path.suffix.lower() not in attach.TYPES:
            self.say(f"Это не картинка: {path.name}")
            return
        if path not in self.attached:
            self.attached.append(path)
            self.refresh_attachments()
            self.say(f"Прикреплено: {path.name}. Напишите вопрос и нажмите Enter (Esc - убрать все).")

    def pick_files(self):
        pattern = " ".join(f"*{ext} *{ext.upper()}" for ext in attach.TYPES)
        paths = filedialog.askopenfilenames(parent=self.root, title="Прикрепить картинку",
                                            initialdir=str(Path.home()),
                                            filetypes=[("Картинки", pattern)])
        for path in paths or ():
            self.add_file(path)
        self.entry.focus_set()

    def paste_image(self, _event):
        path = attach.from_clipboard()
        if path:
            self.add_file(path)
            return "break"  # не вставлять как текст

    def send_attached(self, text):
        prompt = text or "Что на картинке? Ответь по-русски."
        paths, self.attached = self.attached, []
        self.refresh_attachments()
        self.say(prompt, "Вы")
        self.say("Отправляю картинки..." if len(paths) > 1 else "Отправляю картинку...")
        cfg = self.cfg = config.load()
        self.background(lambda: attach.ask(cfg["code"], prompt, paths, self.notes.put), self.say)

    def background(self, work, done):
        """Долгие операции - в отдельном потоке, окно не зависает."""
        self.busy = True

        def job():
            try:
                self.events.put((done, work(), None))
            except Exception as e:
                self.events.put((done, None, e))

        threading.Thread(target=job, daemon=True).start()

    def poll(self):
        while not self.notes.empty():
            self.say(self.notes.get())
        while not self.events.empty():
            done, result, error = self.events.get()
            self.busy = False
            if error:
                self.say(f"Ошибка: {error}")
            else:
                done(result)
        self.root.after(100, self.poll)

    def ask(self, text, handler):
        self.say(text)
        self.pending = handler

    def on_escape(self, _event):
        if self.pending:
            self.pending = None
            self.say("Отменено.")
        elif self.attached:
            self.attached = []
            self.refresh_attachments()
            self.say("Картинки убраны.")
        else:
            self.root.withdraw()

    def on_enter(self, _event):
        text = self.entry.get().strip()
        if self.busy:
            return
        if self.pending:
            self.entry.delete(0, "end")
            handler, self.pending = self.pending, None
            handler(text)
            return
        if self.attached:
            self.entry.delete(0, "end")
            self.send_attached(text)
            return
        if not text:
            return
        self.entry.delete(0, "end")
        self.say(text, "Вы")
        label, confidence = self.model.predict(text)
        label = self.brain.route(label, confidence, text)
        if label is None:
            menu = "  ".join(f"{i}) {n}" for i, n in enumerate(NAMES.values(), 1))
            self.ask(f"Не уверен, что это. Введите номер: {menu}",
                     lambda n: self.choose(n, text))
        else:
            self.dispatch(label, text)

    def choose(self, number, text):
        labels = list(NAMES)
        if number.isdigit() and 1 <= int(number) <= len(labels):
            self.dispatch(labels[int(number) - 1], text)
        else:
            self.say("Отменено.")

    def dispatch(self, label, text):
        self.say(f"Тип задачи: {NAMES[label]}. Выполняю...")
        cfg = self.cfg = config.load()  # ключи могли сохранить в другом окне
        if label == "question":
            try:
                actions.question(text)
                self.say("Открыл вопрос в Google (режим ИИ) в Firefox.")
            except OSError as e:
                self.say(f"Не удалось открыть Firefox: {e}")
        elif label == "image":
            self.background(lambda: self.brain.run("image", cfg, text), self.image_done)
        elif label == "presentation":
            self.background(lambda: self.brain.run("presentation", cfg, text), self.presentation_done)
        elif label == "app":
            self.background(lambda: self.brain.run("app", cfg, text), self.app_done)
        else:
            self.background(lambda: self.brain.run("system", cfg, text), self.system_planned)

    def image_done(self, path):
        self.say(f"Сохранено: {path}")
        self.show_image(path)
        actions.open_office(path, "draw")

    def presentation_done(self, result):
        lines = [f"Презентация готова: {result['slides']} слайдов, картинок {result['pictures']}.",
                 f"PPTX: {result['pptx']}"]
        if result["pdf"]:
            lines.append(f"PDF: {result['pdf']}")
        lines += [f"Замечание: {n}." for n in result["notes"]]
        self.say("\n".join(lines))
        actions.open_office(result["pptx"], "impress")

    def app_done(self, result):
        run, spec = result
        files = ", ".join(str(f.get("path")) for f in spec.get("files", []))
        libs = ", ".join(map(str, spec.get("requirements") or [])) or "нет"
        self.ask(f"Проект: {run.parent}\nФайлы: {files}\nБиблиотеки: {libs}\n"
                 "Это код, написанный ИИ. Enter - запустить, Esc - не запускать.",
                 lambda answer: actions.run_project(run) if not answer else self.say("Не запускаю."))

    def system_planned(self, plan):
        def confirm(answer):
            if answer:
                self.say("Отменено.")
                return
            self.background(lambda: actions.run_system(str(plan["script"])), self.system_done)

        self.ask(f"{plan.get('explanation', '')}\n\n{plan['script']}\n\n"
                 "Enter - выполнить, Esc - отмена.", confirm)

    def system_done(self, result):
        code, output = result
        if code == 0:
            self.say(f"Готово.\n{output}".strip())
            return
        self.say(f"Ошибка (код {code}).\n{output}".strip())
        if self.brain.used >= brain.MAX_TRIES:
            self.say("Лимит попыток исчерпан. Отправьте такой же запрос ещё раз.")
            return
        self.say("Прошу нейросеть исправить команду...")
        cfg = self.cfg = config.load()
        feedback = f"Скрипт выполнился с ошибкой (код {code}). Вывод: {output[:800]}\nИсправь скрипт."
        self.background(lambda: self.brain.run("system", cfg, None, feedback), self.system_planned)

    def settings(self):
        win = tk.Toplevel(self.root)
        win.title("Настройки API")
        titles = {"image": "Ключ 1: картинки",
                  "code": "Ключ 2: команды"}
        ttk.Label(win, wraplength=430, justify="left", text=(
            "Сервис: gemini, openai, openrouter, pollinations (только картинки) или адрес вида "
            "https://api.example.com/v1. Моделей можно указать несколько через запятую: если первая не "
            "ответит, возьмётся следующая. Пока поля пусты, помощник не работает.")).grid(row=0, column=0, columnspan=2, sticky="w", padx=6, pady=6)
        fields, row = {}, 1
        for slot, title in titles.items():
            ttk.Label(win, text=title, font=("DejaVu Sans", 10, "bold")).grid(
                row=row, column=0, columnspan=2, sticky="w", padx=6, pady=(8, 0))
            row += 1
            for name, label in (("provider", "сервис"), ("model", "модель"),
                                ("api_key", "API-ключ")):
                ttk.Label(win, text=label).grid(row=row, column=0, sticky="w", padx=6)
                e = ttk.Entry(win, width=48, show="*" if name == "api_key" else "")
                e.insert(0, self.cfg[slot][name])
                e.grid(row=row, column=1, padx=6, pady=1)
                fields[slot, name] = e
                row += 1

        def save(_event=None):
            for (slot, name), e in fields.items():
                self.cfg[slot][name] = e.get().strip()
            config.save(self.cfg)
            win.destroy()
            self.entry.focus_set()
            self.say("Настройки сохранены.")

        ttk.Button(win, text="Сохранить (Enter)", command=save).grid(row=row, column=1, pady=8)
        win.bind("<Return>", save)
        win.bind("<Escape>", lambda e: win.destroy())
        fields["image", "api_key"].focus_set()


if __name__ == "__main__":
    hidden = "--hidden" in sys.argv
    if single.send_toggle():
        sys.exit(0)
    commands = single.listen()
    root = tk.Tk(className="AiAssistant")
    if hidden:
        root.withdraw()
    app = App(root)
    app.watch(commands)
    root.mainloop()
