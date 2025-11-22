import tkinter as tk
from tkinter import ttk, messagebox, scrolledtext
import socket
import threading
import struct
import time
import sys
import urllib.request
from io import BytesIO

# External dependencies check
try:
    import cv2
    import numpy as np
    import mss
    import pyautogui
    import pyaudio
    from PIL import Image, ImageTk, ImageDraw
    import pystray
    from pystray import MenuItem as item
    from pynput import mouse as local_mouse  # NEW: For detecting local physical input
except ImportError as e:
    print(f"Missing critical dependencies: {e}", file=sys.stderr)
    print("Run: pip install opencv-python mss pyautogui pyaudio pillow numpy pystray pynput", file=sys.stderr)
    sys.exit(1)

# ===========================
# CONFIGURATION & PROTOCOLS
# ===========================

PORT = 5000
HEADER_STRUCT = ">L"
HEADER_SIZE = struct.calcsize(HEADER_STRUCT)

# Data Types
TYPE_VIDEO = 1
TYPE_AUDIO = 2
TYPE_MOUSE_MOVE = 3
TYPE_MOUSE_CLICK = 4
TYPE_KEY_PRESS = 5

# PyAutoGUI Safety (Disable corner failsafe)
pyautogui.FAILSAFE = False

# Audio Config
FORMAT = pyaudio.paInt16
CHANNELS = 1
RATE = 44100
AUDIO_CHUNK = 1024


class NetworkUtils:
    """Helper for sending and receiving packetized data."""

    @staticmethod
    def send_packet(sock, data_type, data_bytes):
        """Sends: [Total Size (4B)][Type (1B)][Payload]"""
        try:
            payload = struct.pack(">B", data_type) + data_bytes
            size = len(payload)
            sock.sendall(struct.pack(HEADER_STRUCT, size) + payload)
        except (ConnectionResetError, BrokenPipeError, socket.error):
            raise ConnectionError("Socket connection broken")

    @staticmethod
    def recv_packet(sock):
        """Receives packet and returns (type, data). Returns (None, None) on fail."""
        try:
            # Read header (Size)
            data = b""
            while len(data) < HEADER_SIZE:
                packet = sock.recv(HEADER_SIZE - len(data))
                if not packet: return None, None
                data += packet

            packed_msg_size = data[:HEADER_SIZE]
            msg_size = struct.unpack(HEADER_STRUCT, packed_msg_size)[0]

            # Read Payload
            data = b""
            while len(data) < msg_size:
                packet = sock.recv(min(4096, msg_size - len(data)))
                if not packet: return None, None
                data += packet

            # First byte is type
            msg_type = data[0]
            msg_payload = data[1:]

            return msg_type, msg_payload
        except (ConnectionResetError, socket.error):
            return None, None


class AudioHandler:
    """Handles Audio Capture and Playback."""

    def __init__(self, log_callback=None):
        self.p = pyaudio.PyAudio()
        self.stream_in = None
        self.stream_out = None
        self.log = log_callback

    def start_input_stream(self):
        try:
            # Attempt to open default input device
            self.stream_in = self.p.open(format=FORMAT,
                                         channels=CHANNELS,
                                         rate=RATE,
                                         input=True,
                                         frames_per_buffer=AUDIO_CHUNK)
        except Exception as e:
            if self.log: self.log(f"Audio Input Warning: {e}")

    def start_output_stream(self):
        try:
            self.stream_out = self.p.open(format=FORMAT,
                                          channels=CHANNELS,
                                          rate=RATE,
                                          output=True,
                                          frames_per_buffer=AUDIO_CHUNK)
        except Exception as e:
            if self.log: self.log(f"Audio Output Warning: {e}")

    def read_chunk(self):
        if self.stream_in:
            try:
                return self.stream_in.read(AUDIO_CHUNK, exception_on_overflow=False)
            except:
                return b'\x00' * AUDIO_CHUNK
        return None

    def write_chunk(self, data):
        if self.stream_out:
            try:
                self.stream_out.write(data)
            except:
                pass

    def close(self):
        try:
            if self.stream_in: self.stream_in.stop_stream(); self.stream_in.close()
            if self.stream_out: self.stream_out.stop_stream(); self.stream_out.close()
            self.p.terminate()
        except:
            pass


class HostServer:
    """
    The Host Machine (Screen Sharer).
    """

    def __init__(self, port=PORT, log_callback=print, reverse_mode=False, target_ip=None):
        self.ip = '0.0.0.0'
        self.port = port
        self.running = False
        self.conn = None
        self.audio = AudioHandler(log_callback)
        self.log = log_callback
        self.reverse_mode = reverse_mode
        self.target_ip = target_ip
        self.server_sock = None
        self.width = 1920
        self.height = 1080
        self.monitor_idx = 1

        # Input Control Flags
        self.last_local_input_time = 0
        self.executing_remote_move = False  # Semaphore to distinguish remote vs local
        self.mouse_listener = None

        # Pre-fetch resolution
        try:
            with mss.mss() as sct:
                self.monitor_idx = 1 if len(sct.monitors) > 1 else 0
                monitor = sct.monitors[self.monitor_idx]
                self.width = monitor["width"]
                self.height = monitor["height"]
        except Exception as e:
            self.log(f"Resolution Init Warning: {e}")

    def start(self):
        self.running = True

        # Start Local Input Listener
        self.mouse_listener = local_mouse.Listener(on_move=self.on_local_move, on_click=self.on_local_click)
        self.mouse_listener.start()

        try:
            if self.reverse_mode:
                # Connect OUT to the client
                self.log(f"[*] Attempting Reverse Connection to {self.target_ip}:{self.port}...")
                self.conn = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                self.conn.settimeout(10)
                self.conn.connect((self.target_ip, self.port))
                self.conn.settimeout(None)
                self.conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                self.log(f"[*] Connected to Controller!")
            else:
                # Standard Server Mode
                self.server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                self.server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                self.server_sock.bind((self.ip, self.port))
                self.server_sock.listen(1)
                self.log(f"[*] Host listening on port {self.port}...")

                self.conn, addr = self.server_sock.accept()
                self.conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                self.log(f"[*] Connection established from {addr}")

            # Start threads
            t1 = threading.Thread(target=self.stream_video, daemon=True)
            t2 = threading.Thread(target=self.stream_audio, daemon=True)
            t3 = threading.Thread(target=self.receive_commands, daemon=True)

            t1.start()
            t2.start()
            t3.start()

            t1.join()

        except Exception as e:
            if self.running: self.log(f"Host Error: {e}")
        finally:
            self.stop()

    # --- Local Input Hooks ---
    def on_local_move(self, x, y):
        # Only register as local activity if we aren't currently executing a remote move
        if not self.executing_remote_move:
            self.last_local_input_time = time.time()

    def on_local_click(self, x, y, button, pressed):
        if not self.executing_remote_move:
            self.last_local_input_time = time.time()

    def stop(self):
        self.running = False
        if self.mouse_listener: self.mouse_listener.stop()
        self.audio.close()
        if self.conn:
            try:
                self.conn.close()
            except:
                pass
        if self.server_sock:
            try:
                self.server_sock.close()
            except:
                pass
        self.log("[*] Host stopped.")

    def stream_video(self):
        self.log("[*] Video stream started.")
        try:
            with mss.mss() as sct:
                while self.running and self.conn:
                    try:
                        monitor = sct.monitors[self.monitor_idx]
                        img = sct.grab(monitor)

                        frame = np.array(img)
                        frame = cv2.cvtColor(frame, cv2.COLOR_BGRA2BGR)

                        # Compression: Quality 40 for internet speed
                        encode_param = [int(cv2.IMWRITE_JPEG_QUALITY), 40]
                        result, encimg = cv2.imencode('.jpg', frame, encode_param)

                        if not result: continue

                        data = encimg.tobytes()
                        NetworkUtils.send_packet(self.conn, TYPE_VIDEO, data)
                        time.sleep(0.03)
                    except Exception as e:
                        self.log(f"Video Error: {e}")
                        break
        except Exception as e:
            self.log(f"MSS Init Error: {e}")

    def stream_audio(self):
        self.audio.start_input_stream()
        while self.running and self.conn:
            data = self.audio.read_chunk()
            if data:
                try:
                    NetworkUtils.send_packet(self.conn, TYPE_AUDIO, data)
                except:
                    break

    def receive_commands(self):
        while self.running and self.conn:
            msg_type, data = NetworkUtils.recv_packet(self.conn)
            if msg_type is None: break

            try:
                # Check if local user is fighting for control
                # If local user moved mouse in last 1.0 seconds, ignore remote move
                if time.time() - self.last_local_input_time < 1.0:
                    continue  # Skip this packet

                self.executing_remote_move = True  # Set flag to prevent feedback loop

                if msg_type == TYPE_MOUSE_MOVE:
                    x, y = struct.unpack(">HH", data)
                    actual_x = int((x / 65535.0) * self.width)
                    actual_y = int((y / 65535.0) * self.height)
                    pyautogui.moveTo(actual_x, actual_y, _pause=False)

                elif msg_type == TYPE_MOUSE_CLICK:
                    button_code, x, y = struct.unpack(">BHH", data)
                    button = 'left' if button_code == 1 else 'right'
                    actual_x = int((x / 65535.0) * self.width)
                    actual_y = int((y / 65535.0) * self.height)
                    pyautogui.click(x=actual_x, y=actual_y, button=button)

                elif msg_type == TYPE_KEY_PRESS:
                    key = data.decode('utf-8')
                    pyautogui.press(key)

                self.executing_remote_move = False  # Reset flag

            except Exception as e:
                self.executing_remote_move = False
                # self.log(f"Cmd Error: {e}")
                pass


class RemoteClient:
    """
    The Controller (Client).
    """

    def __init__(self, target_ip, port=PORT, log_callback=print, video_callback=None, reverse_mode=False):
        self.target_ip = target_ip
        self.port = port
        self.sock = None
        self.server_sock = None  # For reverse mode
        self.running = False
        self.reverse_mode = reverse_mode
        self.audio = AudioHandler(log_callback)
        self.log = log_callback
        self.video_callback = video_callback
        self.recorder = None
        self.last_mouse_x = 0
        self.last_mouse_y = 0

    def start(self):
        self.running = True
        self.sock = None

        try:
            if self.reverse_mode:
                # Listen for Host
                self.log(f"[*] Waiting for Host to connect on port {self.port}...")
                self.server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                self.server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                self.server_sock.bind(('0.0.0.0', self.port))
                self.server_sock.listen(1)
                self.sock, addr = self.server_sock.accept()
                self.log(f"[*] Incoming connection from Host: {addr}")
            else:
                # Connect to Host
                self.log(f"Connecting to {self.target_ip}:{self.port}...")
                self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                self.sock.settimeout(10)
                self.sock.connect((self.target_ip, self.port))
                self.sock.settimeout(None)
                self.log("Connected! Starting...")

            # Critical for fast mouse
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

            self.audio.start_output_stream()
            self.receive_data()

        except socket.timeout:
            self.log("Error: Connection timed out.")
        except Exception as e:
            self.log(f"Connection Error: {e}")
        finally:
            self.cleanup()

    def send_mouse_move(self, norm_x, norm_y):
        if self.sock:
            # Throttle: only send if moved > 2 units to save bandwidth
            if abs(norm_x - self.last_mouse_x) > 2 or abs(norm_y - self.last_mouse_y) > 2:
                data = struct.pack(">HH", norm_x, norm_y)
                NetworkUtils.send_packet(self.sock, TYPE_MOUSE_MOVE, data)
                self.last_mouse_x = norm_x
                self.last_mouse_y = norm_y

    def send_mouse_click(self, button, norm_x, norm_y):
        if self.sock:
            btn_code = 1 if button == 'left' else 2
            data = struct.pack(">BHH", btn_code, norm_x, norm_y)
            NetworkUtils.send_packet(self.sock, TYPE_MOUSE_CLICK, data)

    def send_key(self, char_key):
        if self.sock:
            try:
                NetworkUtils.send_packet(self.sock, TYPE_KEY_PRESS, char_key.encode('utf-8'))
            except:
                pass

    def receive_data(self):
        while self.running:
            msg_type, data = NetworkUtils.recv_packet(self.sock)
            if msg_type is None:
                self.log("Disconnected.")
                break

            if msg_type == TYPE_VIDEO:
                try:
                    nparr = np.frombuffer(data, np.uint8)
                    frame = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
                    if frame is not None:
                        frame_rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                        if self.video_callback:
                            self.video_callback(frame_rgb)

                        # Recording
                        if self.recorder is None:
                            fourcc = cv2.VideoWriter_fourcc(*'XVID')
                            filename = f"rec_{int(time.time())}.avi"
                            self.recorder = cv2.VideoWriter(filename, fourcc, 20.0, (frame.shape[1], frame.shape[0]))
                        self.recorder.write(frame)
                except:
                    pass

            elif msg_type == TYPE_AUDIO:
                self.audio.write_chunk(data)

    def cleanup(self):
        self.running = False
        if self.recorder: self.recorder.release()
        self.audio.close()
        if self.sock:
            try:
                self.sock.close()
            except:
                pass
        if self.server_sock:
            try:
                self.server_sock.close()
            except:
                pass


# ===========================
# MODERN GUI WITH TRAY
# ===========================

class ModernApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Python P2P Remote Desktop")
        self.root.geometry("950x750")
        self.host_server = None
        self.active_client = None
        self.is_reverse_client = tk.BooleanVar(value=False)
        self.tray_icon = None

        # Style
        style = ttk.Style()
        style.theme_use('clam')

        # Notebook
        self.notebook = ttk.Notebook(root)
        self.notebook.pack(fill="both", expand=True, pady=(0, 5))

        # Tabs
        self.tab_host = ttk.Frame(self.notebook)
        self.notebook.add(self.tab_host, text=" SHARE My Screen (Host) ")
        self.setup_host_tab()

        self.tab_client = ttk.Frame(self.notebook)
        self.notebook.add(self.tab_client, text=" CONTROL Remote Screen (Client) ")
        self.setup_client_tab()

        # Log
        self.log_area = scrolledtext.ScrolledText(root, height=6, state='disabled', font=("Consolas", 9))
        self.log_area.pack(fill="x", padx=5, pady=5)

        self.log("Ready. Select a mode above.")

        # Minimize to Tray Protocol
        self.root.protocol("WM_DELETE_WINDOW", self.on_closing)
        self.root.bind("<Unmap>", self.on_unmap)

    def create_tray_image(self):
        # Generate a simple icon (blue circle)
        width = 64
        height = 64
        image = Image.new('RGB', (width, height), (255, 255, 255))
        dc = ImageDraw.Draw(image)
        dc.ellipse((10, 10, 54, 54), fill=(0, 120, 255))
        return image

    def on_unmap(self, event):
        # Check if state is iconic (minimized) and event is from root
        if event.widget == self.root and self.root.state() == 'iconic':
            self.hide_to_tray()

    def hide_to_tray(self):
        self.root.withdraw()  # Hide from taskbar/screen
        if not self.tray_icon:
            menu = (item('Open', self.restore_from_tray), item('Quit', self.quit_app))
            self.tray_icon = pystray.Icon("name", self.create_tray_image(), "Remote Desktop", menu)
            threading.Thread(target=self.tray_icon.run, daemon=True).start()

    def restore_from_tray(self, icon=None, item=None):
        if self.tray_icon:
            self.tray_icon.stop()
            self.tray_icon = None

        self.root.after(0, self.show_window)

    def show_window(self):
        self.root.deiconify()
        self.root.state('normal')

    def on_closing(self):
        self.quit_app()

    def quit_app(self, icon=None, item=None):
        if self.tray_icon:
            self.tray_icon.stop()

        if self.host_server: self.host_server.stop()
        if self.active_client: self.active_client.cleanup()

        self.root.after(0, self.root.destroy)
        self.root.after(100, sys.exit)

    def log(self, message):
        def _log():
            try:
                self.log_area.config(state='normal')
                self.log_area.insert(tk.END, f"[{time.strftime('%H:%M:%S')}] {message}\n")
                self.log_area.see(tk.END)
                self.log_area.config(state='disabled')
            except:
                pass

        self.root.after(0, _log)

    def get_local_ip(self):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            s.close()
            return ip
        except:
            return "127.0.0.1"

    def get_public_ip(self):
        try:
            self.log("Fetching Public IP...")
            ip = urllib.request.urlopen('https://api.ipify.org').read().decode('utf8')
            messagebox.showinfo("Public IP",
                                f"Your Public IP is:\n\n{ip}\n\nIf connecting over Internet, provide THIS IP to the client.\nEnsure Port 5000 is Forwarded on your Router.")
        except Exception as e:
            messagebox.showerror("Error", f"Could not fetch IP: {e}")

    # --- Host Tab ---
    def setup_host_tab(self):
        frame = ttk.Frame(self.tab_host, padding=20)
        frame.pack(fill="both", expand=True)

        ttk.Label(frame, text="Share Screen", font=("Helvetica", 16, "bold")).pack(pady=5)

        # IP Info Frame
        info_frame = ttk.LabelFrame(frame, text="Network Info")
        info_frame.pack(fill="x", pady=10)

        ttk.Label(info_frame, text=f"LAN IP: {self.get_local_ip()}", font=("Consolas", 11, "bold")).pack(side="left",
                                                                                                         padx=10,
                                                                                                         pady=10)
        ttk.Button(info_frame, text="Show Public IP (For Internet)", command=self.get_public_ip).pack(side="right",
                                                                                                      padx=10, pady=10)

        # Connection Mode
        mode_frame = ttk.LabelFrame(frame, text="Connection Mode")
        mode_frame.pack(fill="x", pady=10)

        self.host_mode_var = tk.StringVar(value="standard")

        rb1 = ttk.Radiobutton(mode_frame, text="Standard (Wait for Connection)", variable=self.host_mode_var,
                              value="standard", command=self.toggle_host_inputs)
        rb1.pack(anchor="w", padx=10, pady=5)

        rb2 = ttk.Radiobutton(mode_frame, text="Reverse Connect (Connect TO Controller)", variable=self.host_mode_var,
                              value="reverse", command=self.toggle_host_inputs)
        rb2.pack(anchor="w", padx=10, pady=5)

        # Reverse connect inputs
        self.rev_frame = ttk.Frame(mode_frame)
        ttk.Label(self.rev_frame, text="Controller IP:").pack(side="left")
        self.entry_rev_ip = ttk.Entry(self.rev_frame, width=20)
        self.entry_rev_ip.pack(side="left", padx=5)

        # Start Button
        self.btn_host = ttk.Button(frame, text="Start Sharing", command=self.toggle_host)
        self.btn_host.pack(pady=15)
        self.lbl_status = ttk.Label(frame, text="Status: Stopped", foreground="red")
        self.lbl_status.pack()

    def toggle_host_inputs(self):
        if self.host_mode_var.get() == "reverse":
            self.rev_frame.pack(fill="x", padx=30, pady=5)
        else:
            self.rev_frame.pack_forget()

    def toggle_host(self):
        if self.host_server and self.host_server.running:
            self.host_server.stop()
            self.host_server = None
            self.btn_host.config(text="Start Sharing")
            self.lbl_status.config(text="Status: Stopped", foreground="red")
        else:
            mode = self.host_mode_var.get()
            if mode == "reverse":
                target = self.entry_rev_ip.get().strip()
                if not target: return messagebox.showerror("Error", "Enter Controller IP")
                self.host_server = HostServer(log_callback=self.log, reverse_mode=True, target_ip=target)
            else:
                self.host_server = HostServer(log_callback=self.log)

            threading.Thread(target=self.host_server.start, daemon=True).start()
            self.btn_host.config(text="Stop Sharing")
            self.lbl_status.config(text="Status: Running", foreground="green")

    # --- Client Tab ---
    def setup_client_tab(self):
        frame = ttk.Frame(self.tab_client, padding=10)
        frame.pack(fill="both", expand=True)

        ctrl_frame = ttk.Frame(frame)
        ctrl_frame.pack(fill="x", pady=5)

        # Client Mode Toggle
        ttk.Checkbutton(ctrl_frame, text="Reverse Mode (Wait for Host)", variable=self.is_reverse_client,
                        command=self.toggle_client_inputs).pack(side="left", padx=5)

        self.client_ip_frame = ttk.Frame(ctrl_frame)
        self.client_ip_frame.pack(side="left")
        ttk.Label(self.client_ip_frame, text="Host IP:").pack(side="left")
        self.entry_ip = ttk.Entry(self.client_ip_frame, width=20)
        self.entry_ip.pack(side="left", padx=5)

        self.btn_connect = ttk.Button(ctrl_frame, text="Connect / Wait", command=self.start_client)
        self.btn_connect.pack(side="left", padx=10)

        # View
        self.canvas_frame = ttk.Frame(frame, borderwidth=2, relief="sunken")
        self.canvas_frame.pack(fill="both", expand=True, pady=5)

        self.view_canvas = tk.Canvas(self.canvas_frame, bg="black", cursor="cross")
        self.view_canvas.pack(fill="both", expand=True)

        self.view_canvas.bind("<Motion>", self.on_mouse_move)
        self.view_canvas.bind("<Button-1>", lambda e: self.on_mouse_click(e, 'left'))
        self.view_canvas.bind("<Button-3>", lambda e: self.on_mouse_click(e, 'right'))
        self.root.bind("<Key>", self.on_key)
        self.current_image = None

    def toggle_client_inputs(self):
        if self.is_reverse_client.get():
            self.client_ip_frame.pack_forget()
            self.btn_connect.config(text="Start Listening")
        else:
            self.client_ip_frame.pack(side="left")
            self.btn_connect.config(text="Connect")

    def start_client(self):
        is_reverse = self.is_reverse_client.get()
        ip = self.entry_ip.get().strip()

        if not is_reverse and not ip:
            return messagebox.showerror("Error", "Enter Host IP")

        self.btn_connect.config(state='disabled')

        def _run():
            self.active_client = RemoteClient(ip, log_callback=self.log, video_callback=self.update_view,
                                              reverse_mode=is_reverse)
            self.active_client.start()
            self.root.after(0, lambda: self.btn_connect.config(state='normal'))

        threading.Thread(target=_run, daemon=True).start()

    def update_view(self, frame_rgb):
        def _update():
            cw = self.view_canvas.winfo_width()
            ch = self.view_canvas.winfo_height()
            if cw < 10 or ch < 10: return

            pil_img = Image.fromarray(frame_rgb)
            pil_img = pil_img.resize((cw, ch), Image.Resampling.BILINEAR)

            self.current_image = ImageTk.PhotoImage(pil_img)
            self.view_canvas.create_image(0, 0, image=self.current_image, anchor="nw")

        self.root.after(0, _update)

    def on_mouse_move(self, event):
        if self.active_client and self.active_client.running:
            w = self.view_canvas.winfo_width()
            h = self.view_canvas.winfo_height()
            if w > 0 and h > 0:
                nx = int((event.x / w) * 65535)
                ny = int((event.y / h) * 65535)
                self.active_client.send_mouse_move(nx, ny)

    def on_mouse_click(self, event, btn):
        if self.active_client and self.active_client.running:
            w = self.view_canvas.winfo_width()
            h = self.view_canvas.winfo_height()
            if w > 0 and h > 0:
                nx = int((event.x / w) * 65535)
                ny = int((event.y / h) * 65535)
                self.active_client.send_mouse_click(btn, nx, ny)

    def on_key(self, event):
        if self.notebook.index(self.notebook.select()) == 1:
            if self.active_client and self.active_client.running:
                if event.char:
                    self.active_client.send_key(event.char)


if __name__ == "__main__":
    root = tk.Tk()
    app = ModernApp(root)
    root.mainloop()