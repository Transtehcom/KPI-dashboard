"""Local setup only. Nothing here is served over HTTP or passed on a command line."""
import json
from pathlib import Path
import queue
import sys
import threading
import tkinter as tk
from tkinter import ttk, messagebox

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
from app import call_api


def show(cfg, organization=""):
    window=tk.Tk()
    window.title("Транстехком · API для авторазбора звонков")
    window.resizable(False,False)
    window.configure(bg="#ffffff")
    frame=tk.Frame(window,padx=22,pady=20,bg="white")
    frame.pack(fill="both",expand=True)
    def line(text, *, color="#162850", size=10, bold=False):
        label=tk.Label(frame,text=text,justify="left",anchor="w",bg="white",fg=color,
                       font=("Segoe UI",size,"bold" if bold else "normal"),wraplength=490)
        label.pack(fill="x",pady=(0,8))
        return label
    line("Авторазбор звонков",size=16,bold=True)
    line("OpenAI Batch  ·  GPT-6.3 Astra High  ·  без Fast",color="#08736f",bold=True)
    line("Ключ хранится в зашифрованном виде в вашем профиле Windows. При проверке звонки и письма не передаются.")
    line("Секретный ключ проекта OpenAI",bold=True)
    key=ttk.Entry(frame,show="•",width=58,font=("Segoe UI",11))
    key.pack(fill="x",pady=(0,8))
    def paste(_event=None):
        try:
            value=window.clipboard_get().strip()
            key.delete(0,tk.END)
            key.insert(0,value)
        except tk.TclError:
            info.config(text="Скопируйте ключ и нажмите «Вставить ключ».")
        return "break"
    key.bind("<Control-KeyPress>",lambda e:paste(e) if e.keycode==86 else None)
    ttk.Button(frame,text="Вставить ключ",command=paste).pack(anchor="w",pady=(0,12))
    confirm=tk.BooleanVar(value=False)
    ttk.Checkbutton(frame,variable=confirm,text="У API-организации только бонусные кредиты.\nПлатного баланса и автопополнения нет.").pack(anchor="w",pady=(0,12))
    line("Если подключите банковскую карту или купите кредиты, сначала отключите Batch здесь. OpenAI расходует платные кредиты после бонусных.",color="#785112")
    info=line("Ручной разбор останется на подписке.",color="#3a4185")
    buttons=ttk.Frame(frame)
    buttons.pack(fill="x")
    result=queue.Queue()
    def worker(raw):
        try:
            call_api.connect(cfg,raw,confirmed=True,organization=organization)
            result.put((True,"Ключ проверен и сохранён. Окно можно закрыть."))
        except call_api.ApiError as exc:
            result.put((False,{"access":"Доступ не подтверждён. Проверьте проект, ключ и доступ к Astra.",
                              "credit":"OpenAI сообщил об исчерпании баланса или лимита.",
                              "transient":"Соединение прервалось. Проверьте сеть и повторите."}.get(exc.kind,
                              "Проверьте доступ ключа к моделям и пакетам.")))
        except ValueError:
            result.put((False,"Вставьте секретный ключ проекта целиком и проверьте настройки."))
        except Exception:
            result.put((False,"Не удалось проверить ключ или сохранить его в профиле Windows."))
    def poll():
        try:ok,text=result.get_nowait()
        except queue.Empty:
            window.after(150,poll)
            return
        info.config(text=text,fg="#08736f" if ok else "#ac2540")
        window.protocol("WM_DELETE_WINDOW",window.destroy)
        close.config(state="normal")
        if ok:
            key.delete(0,tk.END)
            window.after(2800,window.destroy)
        else:
            submit.config(state="normal")
            key.config(state="normal")
            if call_api.configured(cfg):detach.config(state="normal")
    def save():
        if not confirm.get() or not key.get().strip():
            info.config(text="Вставьте ключ и проверьте условие о бонусном балансе.")
            return
        raw=key.get().strip()
        key.delete(0,tk.END)
        window.protocol("WM_DELETE_WINDOW",lambda:None)
        for widget in (key,submit,close,detach):widget.config(state="disabled")
        info.config(text="Проверяю доступ к Astra и Batch…")
        threading.Thread(target=worker,args=(raw,),daemon=True).start()
        window.after(150,poll)
    def disconnect():
        if not messagebox.askyesno("Отключить Batch","Новые авторазборы будут идти по подписке. Уже принятые пакеты завершатся."):return
        try:call_api.disable(cfg)
        except Exception:
            info.config(text="Не удалось отключить подключение в текущем профиле.")
            return
        window.destroy()
    submit=ttk.Button(buttons,text="Проверить и сохранить",command=save)
    submit.pack(side="right")
    close=ttk.Button(buttons,text="Закрыть",command=window.destroy)
    close.pack(side="right",padx=8)
    detach=ttk.Button(buttons,text="Отключить Batch",command=disconnect)
    if call_api.configured(cfg):detach.pack(side="left")
    window.update_idletasks()
    window.geometry("+%d+%d"%(max(0,(window.winfo_screenwidth()-window.winfo_width())//2),
                              max(0,(window.winfo_screenheight()-window.winfo_height())//2)))
    window.lift()
    window.attributes("-topmost",True)
    window.after(1200,lambda:window.attributes("-topmost",False))
    key.focus_set()
    window.mainloop()


if __name__=="__main__":
    try:config=json.loads((ROOT/"config.json").read_text(encoding="utf-8-sig"))
    except (OSError,ValueError):
        messagebox.showerror("Авторазбор звонков","Настройки рабочего дашборда недоступны.")
    else:show(config)
