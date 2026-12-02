#!/usr/bin/env python3
"""btb2ac_gui - Windows front end for btb2ac (tkinter/ttk, so it uses the native Windows controls)."""
import math, os, queue, re, struct, sys, threading, traceback, zipfile
import tkinter as tk
import tkinter.font as tkfont
from tkinter import filedialog, messagebox, ttk

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import btb2ac

APP_TITLE = 'BTB to Assetto Corsa Converter'
HINT = 'Select the folder (or .zip) that Bob\'s Track Builder exported from its rFactor tab.'
DOUBLE_SIDED = [('Alpha-tested materials only (recommended)', 'alpha'), ('All two-sided materials', 'all'), ('None', 'none')]
WALLS = [('Simplified invisible collision walls (recommended)', 'proxy'), ('Use the objects themselves, flipped to face the track', 'face'),
         ('Use the objects themselves, double-sided', 'double'), ('Use the objects themselves, as exported', 'none')]
RUN_CHOICES = ['Automatic', 'Clockwise', 'Anti-clockwise']
PNG_MAGIC = b'\x89PNG\r\n\x1a\n'


def png_size(path):
    try:
        with open(path, 'rb') as f:
            h = f.read(24)
        if h[:8] == PNG_MAGIC:
            return struct.unpack('>II', h[16:24])
    except OSError:
        pass
    return None


class App(ttk.Frame):
    def __init__(self, root):
        super().__init__(root, padding=(12, 12, 12, 10))
        self.root, self.q, self.worker, self.result = root, queue.Queue(), None, None
        self._peek_job, self._auto, self._thumb = None, {'name': '', 'title': '', 'out': ''}, None
        self.pack(fill='both', expand=True)
        self.columnconfigure(0, weight=1); self.rowconfigure(0, weight=1)
        keys = ('src', 'name', 'out', 'title', 'author', 'tags', 'country', 'city', 'lat', 'lon', 'length', 'width', 'pitboxes',
                'preview', 'outline')
        v = self.v = {k: tk.StringVar() for k in keys}
        v['spawn'] = tk.StringVar(value='1.0'); v['hotlap'] = tk.StringVar(value='30'); v['dbl'] = tk.StringVar(value=DOUBLE_SIDED[0][0])
        v['run'] = tk.StringVar(value=RUN_CHOICES[0]); v['tags'].set('circuit')
        v['walls'] = tk.StringVar(value=WALLS[0][0]); v['range'] = tk.StringVar(value='120'); v['steep'] = tk.BooleanVar(value=False); v['cams'] = tk.BooleanVar(value=True); v['ai'] = tk.BooleanVar(value=True); v['aisp'] = tk.StringVar(value='2.5'); v['pit'] = tk.BooleanVar(value=True); v['pitw'] = tk.StringVar(value='7'); v['secs'] = tk.BooleanVar(value=True); v['camfix'] = tk.BooleanVar(value=True); v['camh'] = tk.StringVar(value='0'); v['verify'] = tk.BooleanVar(value=True)
        self.inputs = []

        self.nb = ttk.Notebook(self); self.nb.grid(row=0, column=0, sticky='nsew')
        t1 = ttk.Frame(self.nb, padding=10); t2 = ttk.Frame(self.nb, padding=10); t3 = ttk.Frame(self.nb, padding=10)
        self.nb.add(t1, text='Convert'); self.nb.add(t3, text='AI, pits & cameras'); self.nb.add(t2, text='Track details')
        self._build_convert(t1); self._build_extras(t3); self._build_details(t2)

        self.bar = ttk.Progressbar(self, mode='indeterminate'); self.bar.grid(row=1, column=0, sticky='ew', pady=(8, 0))
        f = ttk.Frame(self); f.grid(row=2, column=0, sticky='ew', pady=(8, 0)); f.columnconfigure(0, weight=1)
        self.l_status = ttk.Label(f, text='Ready.'); self.l_status.grid(row=0, column=0, sticky='w')
        self.b_go = ttk.Button(f, text='Convert', default='active', command=self.start); self.b_go.grid(row=0, column=1, padx=(8, 0))
        self.b_open = ttk.Button(f, text='Open output folder', command=self.open_result, state='disabled'); self.b_open.grid(row=0, column=2, padx=(6, 0))
        self.b_close = ttk.Button(f, text='Close', command=self.on_close); self.b_close.grid(row=0, column=3, padx=(6, 0))
        self.inputs.append(self.b_go)

        v['src'].trace_add('write', lambda *a: self._schedule_peek())
        for k in ('out', 'name'):
            v[k].trace_add('write', lambda *a: self._show_result())
        root.bind('<Return>', self._on_return)
        root.protocol('WM_DELETE_WINDOW', self.on_close)
        self.e_src.focus_set()

    # ------------------------------------------------------------------ layout
    def _reg(self, w):
        self.inputs.append(w); return w

    def _field(self, parent, r, label, var, c0=0, width=None, span=1):
        ttk.Label(parent, text=label).grid(row=r, column=c0, sticky='w', padx=(0, 8), pady=(0 if r == 0 else 4, 0))
        e = self._reg(ttk.Entry(parent, textvariable=var, width=width) if width else ttk.Entry(parent, textvariable=var))
        e.grid(row=r, column=c0 + 1, columnspan=span, sticky='ew', pady=(0 if r == 0 else 4, 0))
        return e

    def _wrap(self, group, label):
        group.bind('<Configure>', lambda e: label.configure(wraplength=max(200, e.width - 24)), add='+')

    def _build_convert(self, tab):
        tab.columnconfigure(0, weight=1); tab.rowconfigure(3, weight=1)
        v = self.v
        g = ttk.LabelFrame(tab, text='BTB export (rFactor tab)', padding=8); g.grid(row=0, column=0, sticky='ew'); g.columnconfigure(0, weight=1)
        self.e_src = self._reg(ttk.Entry(g, textvariable=v['src'])); self.e_src.grid(row=0, column=0, sticky='ew')
        self._reg(ttk.Button(g, text='Folder...', command=self.pick_folder)).grid(row=0, column=1, padx=(6, 0))
        self._reg(ttk.Button(g, text='Zip file...', command=self.pick_zip)).grid(row=0, column=2, padx=(6, 0))
        self.l_found = ttk.Label(g, text=HINT, justify='left'); self.l_found.grid(row=1, column=0, columnspan=3, sticky='w', pady=(6, 0))
        self._wrap(g, self.l_found)

        g = ttk.LabelFrame(tab, text='Output', padding=8); g.grid(row=1, column=0, sticky='ew', pady=(8, 0)); g.columnconfigure(1, weight=1)
        self.e_name = self._field(g, 0, 'Track ID:', v['name'], span=2)
        ttk.Label(g, text='Create track in:').grid(row=1, column=0, sticky='w', padx=(0, 8), pady=(4, 0))
        self._reg(ttk.Entry(g, textvariable=v['out'])).grid(row=1, column=1, sticky='ew', pady=(4, 0))
        self._reg(ttk.Button(g, text='Browse...', command=self.pick_out)).grid(row=1, column=2, padx=(6, 0), pady=(4, 0))
        self.l_result = ttk.Label(g, text='', justify='left'); self.l_result.grid(row=2, column=0, columnspan=3, sticky='w', pady=(6, 0))
        self._wrap(g, self.l_result)

        g = ttk.LabelFrame(tab, text='Options', padding=8); g.grid(row=2, column=0, sticky='ew', pady=(8, 0)); g.columnconfigure(3, weight=1)
        ttk.Label(g, text='Spawn height above road (m):').grid(row=0, column=0, sticky='w', padx=(0, 8))
        self.s_spawn = self._reg(ttk.Spinbox(g, from_=0.0, to=5.0, increment=0.5, width=6, textvariable=v['spawn'], format='%.1f')); self.s_spawn.grid(row=0, column=1, sticky='w')
        ttk.Label(g, text='Hotlap start before line (m):').grid(row=0, column=2, sticky='w', padx=(16, 8))
        self.s_hot = self._reg(ttk.Spinbox(g, from_=0, to=500, increment=10, width=6, textvariable=v['hotlap'], format='%.0f')); self.s_hot.grid(row=0, column=3, sticky='w')
        ttk.Label(g, text='Back faces of two-sided materials:').grid(row=1, column=0, sticky='w', padx=(0, 8), pady=(6, 0))
        self.c_dbl = self._reg(ttk.Combobox(g, textvariable=v['dbl'], values=[d[0] for d in DOUBLE_SIDED], state='readonly', width=44)); self.c_dbl.grid(row=1, column=1, columnspan=3, sticky='w', pady=(6, 0))
        ttk.Label(g, text='Collision:').grid(row=2, column=0, sticky='w', padx=(0, 8), pady=(6, 0))
        self.c_walls = self._reg(ttk.Combobox(g, textvariable=v['walls'], values=[w[0] for w in WALLS], state='readonly', width=52)); self.c_walls.grid(row=2, column=1, columnspan=3, sticky='w', pady=(6, 0))
        ttk.Label(g, text='Collision range from track (m):').grid(row=3, column=0, sticky='w', padx=(0, 8), pady=(6, 0))
        self.s_range = self._reg(ttk.Spinbox(g, from_=10, to=1000, increment=10, width=6, textvariable=v['range'], format='%.0f')); self.s_range.grid(row=3, column=1, sticky='w', pady=(6, 0))
        self._reg(ttk.Checkbutton(g, text='Treat near-vertical faces of driveable objects as walls (leave off for kerbs and sidewalks)', variable=v['steep'])).grid(row=4, column=0, columnspan=4, sticky='w', pady=(6, 0))
        self._reg(ttk.Checkbutton(g, text='Verify the KN5 after writing', variable=v['verify'])).grid(row=5, column=0, columnspan=4, sticky='w', pady=(4, 0))

        g = ttk.LabelFrame(tab, text='Log', padding=6); g.grid(row=3, column=0, sticky='nsew', pady=(8, 0)); g.columnconfigure(0, weight=1); g.rowconfigure(0, weight=1)
        fixed = ('Consolas', 9) if 'Consolas' in tkfont.families() else 'TkFixedFont'
        self.log = tk.Text(g, height=6, wrap='word', state='disabled', font=fixed)
        sb = ttk.Scrollbar(g, orient='vertical', command=self.log.yview); self.log.configure(yscrollcommand=sb.set)
        self.log.grid(row=0, column=0, sticky='nsew'); sb.grid(row=0, column=1, sticky='ns')

    def _build_extras(self, tab):
        tab.columnconfigure(0, weight=1); v = self.v
        g = ttk.LabelFrame(tab, text='AI lines', padding=8); g.grid(row=0, column=0, sticky='ew'); g.columnconfigure(1, weight=1)
        self._reg(ttk.Checkbutton(g, text='Generate the AI lines (fast_lane.ai, pit_lane.ai, ideal_line.ai) from the racing line', variable=v['ai'])).grid(row=0, column=0, columnspan=2, sticky='w')
        ttk.Label(g, text='Point spacing (m):').grid(row=1, column=0, sticky='w', padx=(0, 8), pady=(6, 0))
        self.s_aisp = self._reg(ttk.Spinbox(g, from_=1.0, to=10.0, increment=0.5, width=6, textvariable=v['aisp'], format='%.1f')); self.s_aisp.grid(row=1, column=1, sticky='w', pady=(6, 0))
        l = ttk.Label(g, justify='left', text='AC uses the AI line for AI cars, for the replay camera switching and for the sector positions. A line you record in-game replaces it.')
        l.grid(row=2, column=0, columnspan=2, sticky='w', pady=(6, 0)); self._wrap(g, l)
        g = ttk.LabelFrame(tab, text='Pit lane', padding=8); g.grid(row=1, column=0, sticky='ew', pady=(8, 0)); g.columnconfigure(1, weight=1)
        self._reg(ttk.Checkbutton(g, text='Mark the pit lane road (speed limiter zone between the pit-in and pit-out lines)', variable=v['pit'])).grid(row=0, column=0, columnspan=2, sticky='w')
        ttk.Label(g, text='Pit lane road width (m):').grid(row=1, column=0, sticky='w', padx=(0, 8), pady=(6, 0))
        self.s_pitw = self._reg(ttk.Spinbox(g, from_=2.0, to=20.0, increment=1.0, width=6, textvariable=v['pitw'], format='%.0f')); self.s_pitw.grid(row=1, column=1, sticky='w', pady=(6, 0))
        g = ttk.LabelFrame(tab, text='Trackside cameras', padding=8); g.grid(row=2, column=0, sticky='ew', pady=(8, 0)); g.columnconfigure(1, weight=1)
        self._reg(ttk.Checkbutton(g, text='Convert trackside cameras', variable=v['cams'])).grid(row=0, column=0, columnspan=2, sticky='w')
        self._reg(ttk.Checkbutton(g, text='Lift cameras that are below the ground', variable=v['camfix'])).grid(row=1, column=0, columnspan=2, sticky='w', pady=(4, 0))
        ttk.Label(g, text='Raise cameras by (m):').grid(row=2, column=0, sticky='w', padx=(0, 8), pady=(6, 0))
        self.s_camh = self._reg(ttk.Spinbox(g, from_=-5.0, to=50.0, increment=0.5, width=6, textvariable=v['camh'], format='%.1f')); self.s_camh.grid(row=2, column=1, sticky='w', pady=(6, 0))
        g = ttk.LabelFrame(tab, text='Sectors', padding=8); g.grid(row=3, column=0, sticky='ew', pady=(8, 0))
        self._reg(ttk.Checkbutton(g, text='Convert the sector gates (sections.ini)', variable=v['secs'])).grid(row=0, column=0, sticky='w')

    def _build_details(self, tab):
        tab.columnconfigure(0, weight=1)
        v = self.v
        g = ttk.LabelFrame(tab, text='Identity', padding=8); g.grid(row=0, column=0, sticky='ew'); g.columnconfigure(1, weight=1)
        self._field(g, 0, 'Display name:', v['title']); self._field(g, 1, 'Author:', v['author'])
        ttk.Label(g, text='Description:').grid(row=2, column=0, sticky='nw', padx=(0, 8), pady=(4, 0))
        self.t_desc = tk.Text(g, height=3, width=40, wrap='word'); self.t_desc.grid(row=2, column=1, sticky='ew', pady=(4, 0))

        g = ttk.LabelFrame(tab, text='Classification', padding=8); g.grid(row=1, column=0, sticky='ew', pady=(8, 0)); g.columnconfigure(1, weight=1); g.columnconfigure(3, weight=1)
        self._field(g, 0, 'Tags:', v['tags'], span=3)
        self._field(g, 1, 'Country:', v['country']); self._field(g, 1, 'City:', v['city'], c0=2)
        self._field(g, 2, 'Latitude:', v['lat']); self._field(g, 2, 'Longitude:', v['lon'], c0=2)
        l = ttk.Label(g, text='Tags are comma separated. Latitude / longitude are optional (decimal degrees).', justify='left')
        l.grid(row=3, column=0, columnspan=4, sticky='w', pady=(4, 0)); self._wrap(g, l)

        g = ttk.LabelFrame(tab, text='Track data', padding=8); g.grid(row=2, column=0, sticky='ew', pady=(8, 0)); g.columnconfigure(1, weight=1); g.columnconfigure(3, weight=1)
        ttk.Label(g, text='Direction:').grid(row=0, column=0, sticky='w', padx=(0, 8))
        self._reg(ttk.Combobox(g, textvariable=v['run'], values=RUN_CHOICES, state='readonly', width=16)).grid(row=0, column=1, sticky='w')
        self._field(g, 1, 'Length:', v['length'], width=12); self._field(g, 1, 'Width:', v['width'], c0=2, width=12)
        self._field(g, 2, 'Pit boxes:', v['pitboxes'], width=12)
        l = ttk.Label(g, text='Leave empty to measure automatically from the AI line (e.g. 4055m, 7m-8m).', justify='left')
        l.grid(row=3, column=0, columnspan=4, sticky='w', pady=(4, 0)); self._wrap(g, l)

        g = ttk.LabelFrame(tab, text='Images (PNG)', padding=8); g.grid(row=3, column=0, sticky='ew', pady=(8, 0)); g.columnconfigure(1, weight=1)
        ttk.Label(g, text='Preview image:').grid(row=0, column=0, sticky='w', padx=(0, 8))
        self._reg(ttk.Entry(g, textvariable=v['preview'], state='readonly')).grid(row=0, column=1, sticky='ew')
        self._reg(ttk.Button(g, text='Browse...', command=lambda: self.pick_image('preview'))).grid(row=0, column=2, padx=(6, 0))
        self._reg(ttk.Button(g, text='Clear', command=lambda: self.clear_image('preview'))).grid(row=0, column=3, padx=(6, 0))
        ttk.Label(g, text='Outline image:').grid(row=1, column=0, sticky='w', padx=(0, 8), pady=(4, 0))
        self._reg(ttk.Entry(g, textvariable=v['outline'], state='readonly')).grid(row=1, column=1, sticky='ew', pady=(4, 0))
        self._reg(ttk.Button(g, text='Browse...', command=lambda: self.pick_image('outline'))).grid(row=1, column=2, padx=(6, 0), pady=(4, 0))
        self._reg(ttk.Button(g, text='Clear', command=lambda: self.clear_image('outline'))).grid(row=1, column=3, padx=(6, 0), pady=(4, 0))
        self.l_thumb = ttk.Label(g, text='No preview image selected - one is generated from the AI line.', justify='left')
        self.l_thumb.grid(row=2, column=0, columnspan=4, sticky='w', pady=(8, 0))
        self._wrap(g, self.l_thumb)

    # ------------------------------------------------------------------ helpers
    def _on_return(self, e):
        if str(e.widget).endswith('text') or isinstance(e.widget, tk.Text):
            return
        self.start()

    def _show_result(self):
        out, name = self.v['out'].get().strip(), self.v['name'].get().strip()
        self.l_result.configure(text=f'Result: {os.path.join(out, name)}' if out and name else '')

    def _autofill(self, key, value):
        cur = self.v[key].get()
        if cur == '' or cur == self._auto[key]:
            self.v[key].set(value)
        self._auto[key] = value

    def _schedule_peek(self):
        if self._peek_job:
            self.after_cancel(self._peek_job)
        self._peek_job = self.after(350, self._peek)

    def _peek(self):
        self._peek_job = None
        src = self.v['src'].get().strip().strip('"')
        if not src:
            self.l_found.configure(text=HINT); return
        try:
            track, layout = btb2ac.peek_export(src)
        except (ValueError, OSError, zipfile.BadZipFile) as e:
            self.l_found.configure(text=str(e)); return
        self.l_found.configure(text=f"Found track '{track}' with layout '{layout}'.")
        self._autofill('name', btb2ac.default_track_id(track)[:32])
        self._autofill('title', track)
        self._autofill('out', os.path.join(os.path.dirname(os.path.abspath(os.path.normpath(src))), 'ac_tracks'))

    def pick_folder(self):
        d = filedialog.askdirectory(parent=self.root, title='Select the BTB export folder', mustexist=True)
        if d: self.v['src'].set(os.path.normpath(d))

    def pick_zip(self):
        f = filedialog.askopenfilename(parent=self.root, title='Select the BTB export .zip',
                                       filetypes=[('Zip archives', '*.zip'), ('All files', '*.*')])
        if f: self.v['src'].set(os.path.normpath(f))

    def pick_out(self):
        d = filedialog.askdirectory(parent=self.root, title='Select the folder to create the track in', initialdir=self.v['out'].get() or None)
        if d: self.v['out'].set(os.path.normpath(d))

    def pick_image(self, which):
        f = filedialog.askopenfilename(parent=self.root, title=f'Select the {which} image',
                                       filetypes=[('PNG images', '*.png'), ('All files', '*.*')])
        if not f: return
        if not png_size(f):
            messagebox.showwarning(APP_TITLE, 'That file is not a PNG image. Please convert it to PNG first.', parent=self.root); return
        self.v[which].set(os.path.normpath(f)); self._refresh_thumb()

    def clear_image(self, which):
        self.v[which].set(''); self._refresh_thumb()

    def _refresh_thumb(self):
        p = self.v['preview'].get()
        self._thumb = None
        if not p:
            self.l_thumb.configure(text='No preview image selected - one is generated from the AI line.', image=''); return
        w, h = png_size(p) or (0, 0)
        try:
            img = tk.PhotoImage(file=p)
            img = img.subsample(max(1, math.ceil(img.width() / 200)), max(1, math.ceil(img.height() / 113)))
            self._thumb = img
            self.l_thumb.configure(image=img, text=f'{w} x {h} px', compound='top')
        except tk.TclError:
            self.l_thumb.configure(image='', text=f'Preview image selected ({w} x {h} px); thumbnail unavailable.')

    def open_result(self):
        if self.result and os.path.isdir(self.result):
            if sys.platform == 'win32':
                os.startfile(self.result)
            else:
                import subprocess; subprocess.Popen(['xdg-open', self.result])

    def _set_busy(self, busy):
        for w in self.inputs:
            w.state(['disabled'] if busy else ['!disabled'])
        self.t_desc.configure(state='disabled' if busy else 'normal')
        self.b_open.state(['disabled'] if busy or not self.result else ['!disabled'])
        if busy: self.bar.start(12)
        else: self.bar.stop()

    def _append(self, text):
        self.log.configure(state='normal'); self.log.insert('end', text + '\n'); self.log.see('end'); self.log.configure(state='disabled')

    # ------------------------------------------------------------------ actions
    def _warn(self, msg, widget=None, tab=0):
        self.nb.select(tab)
        messagebox.showwarning(APP_TITLE, msg, parent=self.root)
        if widget is not None: widget.focus_set()

    def start(self):
        if self.worker and self.worker.is_alive():
            return
        v = self.v
        src = v['src'].get().strip().strip('"')
        try:
            btb2ac.peek_export(src)
        except (ValueError, OSError, zipfile.BadZipFile) as e:
            self._warn(str(e), self.e_src); return
        name = v['name'].get().strip()
        if not re.fullmatch(r'[a-z0-9_]{1,32}', name):
            self._warn('The track ID must be 1-32 characters: lowercase letters, digits and underscores only.\n'
                       'It becomes the folder and .kn5 file name in Assetto Corsa.', self.e_name); return
        parent = v['out'].get().strip()
        if not parent:
            self._warn('Choose the folder to create the track in.'); return
        try:
            spawn = float(v['spawn'].get().replace(',', '.'))
            if not 0 <= spawn <= 10: raise ValueError
        except ValueError:
            self._warn('Spawn height must be a number between 0 and 10 metres.', self.s_spawn); return
        try:
            hot = float(v['hotlap'].get().replace(',', '.'))
            if not 0 <= hot <= 1000: raise ValueError
        except ValueError:
            self._warn('The hotlap start distance must be a number between 0 and 1000 metres.', self.s_hot); return
        try:
            crange = float(v['range'].get().replace(',', '.'))
            if not 10 <= crange <= 2000: raise ValueError
        except ValueError:
            self._warn('The collision range must be a number between 10 and 2000 metres.', self.s_range); return
        try:
            aisp = float(v['aisp'].get().replace(',', '.'))
            pitw = float(v['pitw'].get().replace(',', '.'))
            if not (1 <= aisp <= 10 and 2 <= pitw <= 20): raise ValueError
        except ValueError:
            self._warn('The AI point spacing must be 1-10 m and the pit lane road width 2-20 m.', tab=1); return
        try:
            camh = float(v['camh'].get().replace(',', '.'))
            if not -5 <= camh <= 50: raise ValueError
        except ValueError:
            self._warn('The camera height offset must be a number between -5 and 50 metres.', self.s_camh, tab=1); return
        for which in ('preview', 'outline'):
            p = v[which].get().strip()
            if p and not png_size(p):
                self._warn(f'The {which} image is missing or not a PNG file.', tab=1); return
        out = os.path.join(parent, name)
        if os.path.isdir(out) and os.listdir(out):
            if not messagebox.askyesno(APP_TITLE, f'The folder\n{out}\nalready contains files.\n\nOverwrite the files the converter writes?',
                                       icon='warning', parent=self.root):
                return
        run = v['run'].get()
        opts = btb2ac.make_options(
            src, out=out, name=name, title=v['title'].get().strip() or None, author=v['author'].get().strip(),
            spawn_height=spawn, hotlap_distance=hot, double_sided=dict(DOUBLE_SIDED)[v['dbl'].get()],
            walls=dict(WALLS)[v['walls'].get()], collision_range=crange, ai_lines=bool(v['ai'].get()), ai_spacing=aisp, pit_limiter=bool(v['pit'].get()), pit_width=pitw, cameras=bool(v['cams'].get()), camera_fix=bool(v['camfix'].get()), sections=bool(v['secs'].get()), camera_height=camh, steep_to_wall=bool(v['steep'].get()), verify=bool(v['verify'].get()),
            description=self.t_desc.get('1.0', 'end').strip(), tags=v['tags'].get().strip(), country=v['country'].get().strip(),
            city=v['city'].get().strip(), lat=v['lat'].get().strip(), lon=v['lon'].get().strip(),
            run='' if run == RUN_CHOICES[0] else run, length=v['length'].get().strip(), width=v['width'].get().strip(),
            pitboxes=v['pitboxes'].get().strip(), preview=v['preview'].get().strip() or None, outline=v['outline'].get().strip() or None)
        self.result = None
        self.log.configure(state='normal'); self.log.delete('1.0', 'end'); self.log.configure(state='disabled')
        self.nb.select(0); self._set_busy(True); self.l_status.configure(text='Converting...')
        self.worker = threading.Thread(target=self._work, args=(opts,), daemon=True); self.worker.start()
        self.root.after(80, self._poll)

    def _work(self, opts):
        try:
            btb2ac.set_log_sink(lambda s: self.q.put(('log', s)))
            self.q.put(('done', btb2ac.convert(opts)))
        except SystemExit as e:
            self.q.put(('error', str(e.code) if e.code else 'The conversion was stopped.'))
        except Exception:
            self.q.put(('error', traceback.format_exc()))

    def _poll(self):
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == 'log':
                    self._append(payload); self.l_status.configure(text=payload[:110])
                elif kind == 'done':
                    self.result = payload; self._set_busy(False); self.l_status.configure(text='Finished.')
                    messagebox.showinfo(APP_TITLE, f'The track was written to:\n{payload}\n\nCopy that folder into your Assetto Corsa '
                                        'installation (content\\tracks) to test it.', parent=self.root)
                    return
                elif kind == 'error':
                    self._set_busy(False); self._append(payload); self.l_status.configure(text='Failed.')
                    messagebox.showerror(APP_TITLE, 'The conversion failed:\n\n' + payload.strip().splitlines()[-1][:400], parent=self.root)
                    return
        except queue.Empty:
            pass
        if (self.worker and self.worker.is_alive()) or not self.q.empty():
            self.root.after(80, self._poll)

    def on_close(self):
        if self.worker and self.worker.is_alive():
            if not messagebox.askokcancel(APP_TITLE, 'A conversion is still running. Quit anyway?', icon='warning', parent=self.root):
                return
        self.root.destroy()


def main():
    if sys.platform == 'win32':
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)      # crisp text on scaled displays
        except Exception:
            pass
    root = tk.Tk(); root.title(APP_TITLE)
    style = ttk.Style(root)
    if 'vista' in style.theme_names():
        style.theme_use('vista')                               # native Windows look
    App(root); root.minsize(700, 780); root.geometry('760x840')
    root.mainloop()


if __name__ == '__main__':
    main()
