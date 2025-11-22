import tkinter as tk
from tkinter import ttk, messagebox, scrolledtext
import socket
import threading
import struct
import time
import sys
import urllib.request
import platform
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
    from pynput import mouse as local_mouse
except ImportError as e:
    print(f"Missing critical dependencies: {e}", file=sys.stderr)
    print("Run: pip install opencv-python mss pyautogui pyaudio pillow numpy pystray pynput", file=sys.stderr)
    sys.exit(1)

# ===========================
# CONFIGURATION & PROTOCOLS
# ===========================

DEFAULT_PORT = 5000
BROADCAST_PORT = 5001  # UDP Port for discovery (Fixed)
HEADER_STRUCT = ">L"
HEADER_SIZE = struct.calcsize(HEADER_STRUCT)

# Data Types
TYPE_VIDEO = 1
TYPE_AUDIO = 2
TYPE_MOUSE_MOVE = 3
TYPE_MOUSE_CLICK = 4
TYPE_KEY_PRESS = 5
TYPE_AUTH = 10  # Handshake: Client sends password
TYPE_AUTH_RESPONSE = 11  # Handshake: Server sends result (1=OK, 0=FAIL)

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

    def find_input_device(self):
        """Tries to find Stereo Mix or a Loopback device."""
        device_index = None
        try:
            info = self.p.get_host_api_info_by_index(0)
            numdevices = info.get('deviceCount')
            for i in range(0, numdevices):
                dev = self.p.get_device_info_by_host_api_device_index(0, i)
                if dev.get('maxInputChannels') > 0:
                    name = dev.get('name')
                    if "Stereo Mix" in name or "Monitor" in name:
                        device_index = i
                        if self.log: self.log(f"[*] Audio: Found System Audio device: {name}")
                        break
            if device_index is None:
                if self.log: self.log("[*] Audio: Using Default Microphone")
        except:
            pass
        return device_index

    def start_input_stream(self):
        try:
            dev_index = self.find_input_device()
            self.stream_in = self.p.open(format=FORMAT,
                                         channels=CHANNELS,
                                         rate=RATE,
                                         input=True,
                                         input_device_index=dev_index,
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

    def __init__(self, port=DEFAULT_PORT, log_callback=print, reverse_mode=False, target_ip=None, password=""):
        self.ip = '0.0.0.0'
        self.port = port
        self.password = password
        self.running = False
        self.conn = None
        self.audio = AudioHandler(log_callback)
        self.log = log_callback
        self.reverse_mode = reverse_mode
        self.target_ip = target_ip
        self.server_sock = None
        self.broadcast_sock = None
        self.width = 1920
        self.height = 1080
        self.monitor_idx = 1

        # Input Control
        self.last_local_input_time = 0
        self.executing_remote_move = False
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

        # Start Discovery Broadcaster (only in Standard Mode)
        if not self.reverse_mode:
            threading.Thread(target=self.broadcast_presence, daemon=True).start()

        try:
            if self.reverse_mode:
                self.log(f"[*] Attempting Reverse Connection to {self.target_ip}:{self.port}...")
                self.conn = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                self.conn.settimeout(10)
                self.conn.connect((self.target_ip, self.port))
                self.conn.settimeout(None)
                self.conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                self.log(f"[*] Connected to Controller! Verifying Password...")
            else:
                self.server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                self.server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                self.server_sock.bind((self.ip, self.port))
                self.server_sock.listen(1)
                self.log(f"[*] Host listening on port {self.port}...")

                self.conn, addr = self.server_sock.accept()
                self.conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                self.log(f"[*] Connection established from {addr}. Verifying Password...")

            # --- AUTHENTICATION STEP ---
            if not self.handle_authentication():
                self.log("[!] Authentication Failed. Closing connection.")
                self.stop()
                return
            self.log("[*] Password Accepted. Session Started.")
            # ---------------------------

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

    def handle_authentication(self):
        """Wait for password packet from client."""
        try:
            # 10 second timeout for auth
            self.conn.settimeout(10)
            msg_type, data = NetworkUtils.recv_packet(self.conn)
            self.conn.settimeout(None)

            if msg_type == TYPE_AUTH:
                received_pass = data.decode('utf-8')
                if received_pass == self.password:
                    # Send OK
                    NetworkUtils.send_packet(self.conn, TYPE_AUTH_RESPONSE, b'\x01')  # 1 = True
                    return True
                else:
                    # Send Fail
                    NetworkUtils.send_packet(self.conn, TYPE_AUTH_RESPONSE, b'\x00')  # 0 = False
                    return False
            return False
        except Exception as e:
            self.log(f"Auth Error: {e}")
            return False

    def broadcast_presence(self):
        """UDP Broadcast to announce server existence to LAN."""
        try:
            udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            udp.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)

            # Bind to the actual LAN IP
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                s.connect(("8.8.8.8", 80))
                local_ip = s.getsockname()[0]
                s.close()
                udp.bind((local_ip, 0))
            except:
                pass

            hostname = socket.gethostname()
            # Broadcast the customized port
            message = f"P2P_HOST|{hostname}|{self.port}".encode('utf-8')

            while self.running:
                try:
                    udp.sendto(message, ('<broadcast>', BROADCAST_PORT))
                except OSError:
                    udp.sendto(message, ('255.255.255.255', BROADCAST_PORT))
                time.sleep(2)
        except Exception as e:
            self.log(f"Discovery Error: {e}")

    def on_local_move(self, x, y):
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

                        encode_param = [int(cv2.IMWRITE_JPEG_QUALITY), 40]
                        result, encimg = cv2.imencode('.jpg', frame, encode_param)

                        if not result: continue

                        data = encimg.tobytes()
                        NetworkUtils.send_packet(self.conn, TYPE_VIDEO, data)
                        time.sleep(0.03)
                    except Exception as e:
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
                # Anti-fight logic
                if time.time() - self.last_local_input_time < 1.0:
                    continue

                self.executing_remote_move = True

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

                self.executing_remote_move = False

            except Exception as e:
                self.executing_remote_move = False
                pass


class RemoteClient:
    """
    The Controller (Client).
    """

    def __init__(self, target_ip, port=DEFAULT_PORT, log_callback=print, video_callback=None, reverse_mode=False,
                 password=""):
        self.target_ip = target_ip
        self.port = port
        self.password = password
        self.sock = None
        self.server_sock = None  # For reverse mode
        self.running = False
        self.reverse_mode = reverse_mode
        self.audio = AudioHandler(log_callback)
        self.log = log_callback
        self.video_callback = video_callback
        self.recorder = None
        self.is_recording = False
        self.last_mouse_x = 0
        self.last_mouse_y = 0

    def start(self):
        self.running = True
        self.sock = None

        try:
            if self.reverse_mode:
                self.log(f"[*] Waiting for Host to connect on port {self.port}...")
                self.server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                self.server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                self.server_sock.bind(('0.0.0.0', self.port))
                self.server_sock.listen(1)
                self.sock, addr = self.server_sock.accept()
                self.log(f"[*] Incoming connection from Host: {addr}")
            else:
                self.log(f"Connecting to {self.target_ip}:{self.port}...")
                self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                self.sock.settimeout(10)
                self.sock.connect((self.target_ip, self.port))
                self.sock.settimeout(None)
                self.log("Connected! Authenticating...")

            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

            # --- AUTHENTICATION STEP ---
            if not self.perform_handshake():
                self.log("[!] Password Rejected by Host.")
                self.cleanup()
                return
            self.log("[*] Password Accepted. Session Active.")
            # ---------------------------

            self.audio.start_output_stream()
            self.receive_data()

        except socket.timeout:
            self.log("Error: Connection timed out.")
        except Exception as e:
            self.log(f"Connection Error: {e}")
        finally:
            self.cleanup()

    def perform_handshake(self):
        try:
            # Send Password
            NetworkUtils.send_packet(self.sock, TYPE_AUTH, self.password.encode('utf-8'))

            # Receive Response
            self.sock.settimeout(10)
            msg_type, data = NetworkUtils.recv_packet(self.sock)
            self.sock.settimeout(None)

            if msg_type == TYPE_AUTH_RESPONSE:
                is_ok = (data == b'\x01')
                return is_ok
            return False
        except Exception as e:
            self.log(f"Handshake Error: {e}")
            return False

    def start_recording(self):
        if not self.is_recording:
            self.is_recording = True
            self.log("[*] Recording requested... (Will start on next frame)")

    def stop_recording(self):
        if self.is_recording:
            self.is_recording = False
            if self.recorder:
                self.recorder.release()
                self.recorder = None
                self.log("[*] Recording stopped and saved.")
            else:
                self.log("[*] Recording stopped (was not active).")

    def send_mouse_move(self, norm_x, norm_y):
        if self.sock:
            # Throttle > 2 units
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

                        # Recording Logic
                        if self.is_recording:
                            if self.recorder is None:
                                fourcc = cv2.VideoWriter_fourcc(*'mp4v')
                                filename = f"rec_{int(time.time())}.mp4"
                                self.recorder = cv2.VideoWriter(filename, fourcc, 20.0,
                                                                (frame.shape[1], frame.shape[0]))
                                self.log(f"[*] Recording started: {filename}")
                            self.recorder.write(frame)
                except:
                    pass

            elif msg_type == TYPE_AUDIO:
                self.audio.write_chunk(data)

    def cleanup(self):
        self.running = False
        if self.recorder:
            self.recorder.release()
            self.log("[*] Recording saved.")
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
# MODERN GUI WITH TRAY & DISCOVERY
# ===========================

class ModernApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Python P2P Remote Desktop (Smart Discovery)")
        self.root.geometry("1000x850")
        self.host_server = None
        self.active_client = None
        self.is_reverse_client = tk.BooleanVar(value=False)
        self.tray_icon = None
        self.discovered_peers = []
        self.fullscreen_window = None
        self.fs_canvas = None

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

    # ... [Tray Functions Omitted for Brevity - Same as before] ...
    def create_tray_image(self):
        width = 64
        height = 64
        image = Image.new('RGB', (width, height), (255, 255, 255))
        dc = ImageDraw.Draw(image)
        dc.ellipse((10, 10, 54, 54), fill=(0, 120, 255))
        return image

    def on_unmap(self, event):
        if event.widget == self.root and self.root.state() == 'iconic':
            self.hide_to_tray()

    def hide_to_tray(self):
        self.root.withdraw()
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
        if self.tray_icon: self.tray_icon.stop()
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

        # IP Info
        info_frame = ttk.LabelFrame(frame, text="Network Info")
        info_frame.pack(fill="x", pady=10)
        ttk.Label(info_frame, text=f"LAN IP: {self.get_local_ip()}", font=("Consolas", 11, "bold")).pack(side="left",
                                                                                                         padx=10,
                                                                                                         pady=10)
        ttk.Button(info_frame, text="Show Public IP", command=self.get_public_ip).pack(side="right", padx=10, pady=10)

        # Configuration
        conf_frame = ttk.LabelFrame(frame, text="Configuration")
        conf_frame.pack(fill="x", pady=10)

        ttk.Label(conf_frame, text="Port:").pack(side="left", padx=10)
        self.entry_host_port = ttk.Entry(conf_frame, width=8)
        self.entry_host_port.insert(0, str(DEFAULT_PORT))
        self.entry_host_port.pack(side="left", padx=5)

        ttk.Label(conf_frame, text="Password:").pack(side="left", padx=10)
        self.entry_host_pass = ttk.Entry(conf_frame, width=15, show="*")
        self.entry_host_pass.pack(side="left", padx=5)

        # Connection Mode
        mode_frame = ttk.LabelFrame(frame, text="Connection Mode")
        mode_frame.pack(fill="x", pady=10)
        self.host_mode_var = tk.StringVar(value="standard")
        rb1 = ttk.Radiobutton(mode_frame, text="Standard (Wait for Connection + Broadcast Presence)",
                              variable=self.host_mode_var, value="standard", command=self.toggle_host_inputs)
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
            password = self.entry_host_pass.get()

            # Validate Port
            try:
                port = int(self.entry_host_port.get().strip())
            except ValueError:
                return messagebox.showerror("Error", "Invalid Port Number")

            if mode == "reverse":
                target = self.entry_rev_ip.get().strip()
                if not target: return messagebox.showerror("Error", "Enter Controller IP")
                self.host_server = HostServer(port=port, log_callback=self.log, reverse_mode=True, target_ip=target,
                                              password=password)
            else:
                self.host_server = HostServer(port=port, log_callback=self.log, password=password)

            threading.Thread(target=self.host_server.start, daemon=True).start()
            self.btn_host.config(text="Stop Sharing")
            self.lbl_status.config(text=f"Status: Running on Port {port}", foreground="green")

    # --- Client Tab ---
    def setup_client_tab(self):
        frame = ttk.Frame(self.tab_client, padding=10)
        frame.pack(fill="both", expand=True)

        # Top Config
        top_frame = ttk.Frame(frame)
        top_frame.pack(fill="x", pady=5)

        ttk.Checkbutton(top_frame, text="Reverse Mode (Wait for Host)", variable=self.is_reverse_client,
                        command=self.toggle_client_inputs).pack(side="left", padx=5)

        # Connection Controls
        ctrl_frame = ttk.LabelFrame(frame, text="Connection")
        ctrl_frame.pack(fill="x", pady=5)

        # Standard Connection Frame
        self.client_ip_frame = ttk.Frame(ctrl_frame)
        self.client_ip_frame.pack(fill="x", pady=5)

        ttk.Label(self.client_ip_frame, text="Host IP:").pack(side="left", padx=5)
        self.entry_ip = ttk.Entry(self.client_ip_frame, width=15)
        self.entry_ip.pack(side="left", padx=5)

        ttk.Label(self.client_ip_frame, text="Port:").pack(side="left", padx=5)
        self.entry_client_port = ttk.Entry(self.client_ip_frame, width=6)
        self.entry_client_port.insert(0, str(DEFAULT_PORT))
        self.entry_client_port.pack(side="left", padx=5)

        ttk.Label(self.client_ip_frame, text="Password:").pack(side="left", padx=5)
        self.entry_client_pass = ttk.Entry(self.client_ip_frame, width=10, show="*")
        self.entry_client_pass.pack(side="left", padx=5)

        self.btn_connect = ttk.Button(self.client_ip_frame, text="Connect", command=self.start_client)
        self.btn_connect.pack(side="left", padx=10)

        self.btn_disconnect = ttk.Button(self.client_ip_frame, text="Disconnect", command=self.client_disconnect,
                                         state='disabled')
        self.btn_disconnect.pack(side="left", padx=5)

        # Peer List Frame
        self.peer_frame = ttk.LabelFrame(frame, text="Discovered Peers (LAN Only)")
        self.peer_frame.pack(fill="x", pady=5)

        btn_scan = ttk.Button(self.peer_frame, text="Scan for Hosts", command=self.scan_for_peers)
        btn_scan.pack(pady=5)

        self.list_peers = tk.Listbox(self.peer_frame, height=4)
        self.list_peers.pack(fill="x", padx=5, pady=5)
        self.list_peers.bind('<<ListboxSelect>>', self.on_peer_select)

        # Session Tools (Recording & Full Screen)
        tools_frame = ttk.LabelFrame(frame, text="Session Tools")
        tools_frame.pack(fill="x", pady=5)

        self.btn_start_rec = ttk.Button(tools_frame, text="Start Recording", command=self.client_start_rec,
                                        state='disabled')
        self.btn_start_rec.pack(side="left", padx=10, pady=5)

        self.btn_stop_rec = ttk.Button(tools_frame, text="Stop Recording", command=self.client_stop_rec,
                                       state='disabled')
        self.btn_stop_rec.pack(side="left", padx=10, pady=5)

        self.btn_fullscreen = ttk.Button(tools_frame, text="Full Screen", command=self.toggle_fullscreen,
                                         state='disabled')
        self.btn_fullscreen.pack(side="right", padx=10, pady=5)

        # View
        self.canvas_frame = ttk.Frame(frame, borderwidth=2, relief="sunken")
        self.canvas_frame.pack(fill="both", expand=True, pady=5)

        self.view_canvas = tk.Canvas(self.canvas_frame, bg="black", cursor="cross")
        self.view_canvas.pack(fill="both", expand=True)
        self.view_canvas.bind("<Motion>", lambda e: self.on_mouse_move(e, source="main"))
        self.view_canvas.bind("<Button-1>", lambda e: self.on_mouse_click(e, 'left', source="main"))
        self.view_canvas.bind("<Button-3>", lambda e: self.on_mouse_click(e, 'right', source="main"))
        self.root.bind("<Key>", self.on_key)
        self.current_image = None

    def toggle_client_inputs(self):
        if self.is_reverse_client.get():
            self.client_ip_frame.pack_forget()
            self.peer_frame.pack_forget()
            self.btn_connect.config(text="Start Listening")
            self.btn_connect.pack(pady=10)  # Repack button standalone
        else:
            self.client_ip_frame.pack(fill="x", pady=5)
            self.peer_frame.pack(fill="x", pady=5)
            self.btn_connect.pack(side="left", padx=10)
            self.btn_connect.config(text="Connect")

    def scan_for_peers(self):
        self.list_peers.delete(0, tk.END)
        self.discovered_peers = []
        self.log("Scanning LAN for 3 seconds...")

        # Get own IP to filter out self-discovery
        my_ip = self.get_local_ip()

        def _scan():
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)  # Enable listening to broadcasts
            sock.settimeout(3.0)

            try:
                sock.bind(('', BROADCAST_PORT))
            except Exception as e:
                self.log(f"Scan Bind Error: {e}")
                return

            start_time = time.time()
            found = set()

            while time.time() - start_time < 3.0:
                try:
                    data, addr = sock.recvfrom(1024)

                    # FIX 2: Filter out own IP (Self-Discovery)
                    if addr[0] == my_ip:
                        continue

                    msg = data.decode('utf-8')
                    if msg.startswith("P2P_HOST"):
                        parts = msg.split("|")
                        if len(parts) >= 3:
                            name = parts[1]
                            port = parts[2] if len(parts) > 2 else str(DEFAULT_PORT)
                            ip = addr[0]
                            unique_id = f"{name} ({ip}:{port})"

                            if unique_id not in found:
                                found.add(unique_id)
                                self.discovered_peers.append((name, ip, port))
                                self.root.after(0, lambda u=unique_id: self.list_peers.insert(tk.END, u))
                except socket.timeout:
                    break
                except:
                    pass
            sock.close()

            if len(found) == 0:
                self.log("Scan complete. No peers found.")
                self.log("Note: Ensure Firewall allows Python UDP traffic.")
            else:
                self.log(f"Scan complete. Found {len(found)} remote peers.")

        threading.Thread(target=_scan, daemon=True).start()

    def on_peer_select(self, event):
        selection = self.list_peers.curselection()
        if selection:
            index = selection[0]
            name, ip, port = self.discovered_peers[index]
            self.entry_ip.delete(0, tk.END)
            self.entry_ip.insert(0, ip)
            self.entry_client_port.delete(0, tk.END)
            self.entry_client_port.insert(0, str(port))

    def client_start_rec(self):
        if self.active_client:
            self.active_client.start_recording()
            self.btn_start_rec.config(state='disabled')
            self.btn_stop_rec.config(state='normal')

    def client_stop_rec(self):
        if self.active_client:
            self.active_client.stop_recording()
            self.btn_start_rec.config(state='normal')
            self.btn_stop_rec.config(state='disabled')

    def client_disconnect(self):
        if self.active_client:
            self.active_client.cleanup()
            self.active_client = None

        self.reset_client_ui()
        self.view_canvas.delete("all")
        self.log("Disconnected from session.")

    def reset_client_ui(self):
        self.btn_connect.config(state='normal')
        self.btn_disconnect.config(state='disabled')
        self.btn_start_rec.config(state='disabled')
        self.btn_stop_rec.config(state='disabled')
        self.btn_fullscreen.config(state='disabled')
        self.close_fullscreen()

    def start_client(self):
        is_reverse = self.is_reverse_client.get()
        ip = self.entry_ip.get().strip()
        password = self.entry_client_pass.get()

        # Validate Port
        try:
            port = int(self.entry_client_port.get().strip())
        except ValueError:
            return messagebox.showerror("Error", "Invalid Port Number")

        if not is_reverse and not ip:
            return messagebox.showerror("Error", "Enter Host IP")

        self.btn_connect.config(state='disabled')

        def _run():
            self.active_client = RemoteClient(ip, port=port, log_callback=self.log, video_callback=self.update_view,
                                              reverse_mode=is_reverse, password=password)

            # Enable buttons on successful start
            self.root.after(0, lambda: self.btn_start_rec.config(state='normal'))
            self.root.after(0, lambda: self.btn_disconnect.config(state='normal'))
            self.root.after(0, lambda: self.btn_fullscreen.config(state='normal'))

            self.active_client.start()

            # Reset UI on disconnect
            self.root.after(0, self.reset_client_ui)

        threading.Thread(target=_run, daemon=True).start()

    def toggle_fullscreen(self):
        if self.fullscreen_window:
            self.close_fullscreen()
        else:
            self.open_fullscreen()

    def open_fullscreen(self):
        self.fullscreen_window = tk.Toplevel(self.root)
        self.fullscreen_window.title("Remote Desktop - Full Screen")
        self.fullscreen_window.attributes("-fullscreen", True)
        self.fullscreen_window.bind("<Escape>", lambda e: self.close_fullscreen())

        # Canvas
        self.fs_canvas = tk.Canvas(self.fullscreen_window, bg="black", cursor="cross")
        self.fs_canvas.pack(fill="both", expand=True)

        # Bind inputs
        self.fs_canvas.bind("<Motion>", lambda e: self.on_mouse_move(e, source="fs"))
        self.fs_canvas.bind("<Button-1>", lambda e: self.on_mouse_click(e, 'left', source="fs"))
        self.fs_canvas.bind("<Button-3>", lambda e: self.on_mouse_click(e, 'right', source="fs"))
        self.fullscreen_window.bind("<Key>", self.on_key)
        self.fullscreen_window.focus_set()

        # Show prompt
        self.log("Entered Full Screen. Press ESC to exit.")

    def close_fullscreen(self):
        if self.fullscreen_window:
            self.fullscreen_window.destroy()
            self.fullscreen_window = None
            self.fs_canvas = None

    def update_view(self, frame_rgb):
        def _update():
            # Determine target canvas
            if self.fullscreen_window and self.fs_canvas:
                target_canvas = self.fs_canvas
            else:
                target_canvas = self.view_canvas

            cw = target_canvas.winfo_width()
            ch = target_canvas.winfo_height()
            if cw < 10 or ch < 10: return

            pil_img = Image.fromarray(frame_rgb)
            pil_img = pil_img.resize((cw, ch), Image.Resampling.BILINEAR)

            self.current_image = ImageTk.PhotoImage(pil_img)
            target_canvas.create_image(0, 0, image=self.current_image, anchor="nw")

        self.root.after(0, _update)

    def on_mouse_move(self, event, source="main"):
        if self.active_client and self.active_client.running:
            if source == "fs" and self.fs_canvas:
                c = self.fs_canvas
            else:
                c = self.view_canvas

            w = c.winfo_width()
            h = c.winfo_height()

            if w > 0 and h > 0:
                nx = int((event.x / w) * 65535)
                ny = int((event.y / h) * 65535)
                self.active_client.send_mouse_move(nx, ny)

    def on_mouse_click(self, event, btn, source="main"):
        if self.active_client and self.active_client.running:
            if source == "fs" and self.fs_canvas:
                c = self.fs_canvas
            else:
                c = self.view_canvas

            w = c.winfo_width()
            h = c.winfo_height()

            if w > 0 and h > 0:
                nx = int((event.x / w) * 65535)
                ny = int((event.y / h) * 65535)
                self.active_client.send_mouse_click(btn, nx, ny)

    def on_key(self, event):
        # Allow key inputs if client tab is selected OR if fullscreen is active
        is_client_tab = (self.notebook.index(self.notebook.select()) == 1)
        if (is_client_tab or self.fullscreen_window) and self.active_client and self.active_client.running:
            if event.char:
                self.active_client.send_key(event.char)


if __name__ == "__main__":
    root = tk.Tk()
    app = ModernApp(root)
    root.mainloop()