"""
Unified P2P Screen Sharing and Remote Control Application
Acts as both Server and Client with Recording and Audio

Requirements:
pip install opencv-python pillow pyautogui pynput mss numpy websockets pyaudio wave pystray

Usage:
python remote_control.py

Features:
- Server and Client in one application
- Internet connectivity (P2P with relay support)
- Screen recording with audio
- Audio streaming
- Full remote control
- System tray support
"""

import asyncio
import websockets
import json
import base64
import io
import threading
import sys
import socket
from datetime import datetime
import hashlib
import tkinter as tk
from tkinter import messagebox, ttk, scrolledtext, filedialog
from PIL import Image, ImageTk, ImageDraw
import queue
import time
import wave
import struct

try:
    import mss
    import pyautogui
    from pynput import mouse, keyboard
    import cv2
    import numpy as np
    import pyaudio
    import pystray
    from pystray import MenuItem as item
except ImportError as e:
    print(f"Missing required package: {e}")
    print("Install with: pip install opencv-python pillow pyautogui pynput mss numpy websockets pyaudio pystray")
    sys.exit(1)

# Disable PyAutoGUI failsafe
pyautogui.FAILSAFE = False


class UnifiedRemoteControl:
    def __init__(self):
        self.mode = None  # 'server' or 'client'
        self.password = ""
        self.server_host = "0.0.0.0"
        self.server_port = 8765
        self.client_host = ""
        self.client_port = 8765

        # Server components
        self.server_websocket = None
        self.server_running = False
        self.authenticated_clients = set()
        self.screen_capture = mss.mss()
        self.mouse_controller = mouse.Controller()
        self.keyboard_controller = keyboard.Controller()
        self.screen_width, self.screen_height = pyautogui.size()

        # Client components
        self.client_websocket = None
        self.client_connected = False
        self.client_authenticated = False
        self.client_running = False
        self.current_frame = None
        self.remote_width = 1920
        self.remote_height = 1080

        # Recording components
        self.recording = False
        self.video_writer = None
        self.audio_frames = []
        self.record_start_time = None
        self.audio_stream = None
        self.audio_recorder = None

        # Audio streaming
        self.audio_queue = queue.Queue()
        self.audio_player = None
        self.audio_capture = None

        # GUI setup
        self.root = tk.Tk()
        self.root.title("Unified P2P Remote Control")
        self.root.geometry("1400x850")
        self.root.protocol("WM_DELETE_WINDOW", self.on_minimize_to_tray)

        # System tray
        self.tray_icon = None
        self.is_minimized_to_tray = False

        # Tkinter variables (must be created after root window)
        self.audio_enabled = tk.BooleanVar(value=True)
        self.record_audio_var = tk.BooleanVar(value=True)
        self.mode_var = tk.StringVar(value="server")
        self.record_path_var = tk.StringVar(value="recording.avi")
        self.quality_var = tk.IntVar(value=70)
        self.fps_var = tk.IntVar(value=20)

        # Setup system tray
        self.setup_tray_icon()

        self.setup_gui()

    def setup_gui(self):
        """Setup the unified GUI interface"""
        # Create notebook for tabs
        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

        # Setup tabs
        self.setup_connection_tab()
        self.setup_viewer_tab()
        self.setup_recording_tab()
        self.setup_console_tab()

    def setup_tray_icon(self):
        """Setup system tray icon"""
        # Create a simple icon image
        icon_image = Image.new('RGB', (64, 64), color='#2196F3')
        draw = ImageDraw.Draw(icon_image)
        draw.rectangle([10, 10, 54, 54], fill='white', outline='#1976D2', width=3)
        draw.ellipse([20, 20, 44, 44], fill='#2196F3')

        # Create menu
        menu = pystray.Menu(
            item('Show', self.show_window, default=True),
            item('Hide', self.hide_window),
            pystray.Menu.SEPARATOR,
            item('Server Status', self.show_server_status),
            item('Client Status', self.show_client_status),
            pystray.Menu.SEPARATOR,
            item('Exit', self.quit_application)
        )

        # Create tray icon
        self.tray_icon = pystray.Icon("remote_control", icon_image, "P2P Remote Control", menu)

    def show_window(self, icon=None, item=None):
        """Show the main window"""
        self.is_minimized_to_tray = False
        self.root.deiconify()
        self.root.state('normal')
        self.root.lift()
        self.root.focus_force()

    def hide_window(self, icon=None, item=None):
        """Hide window to tray"""
        self.on_minimize_to_tray()

    def show_server_status(self, icon=None, item=None):
        """Show server status notification"""
        if self.server_running:
            status = f"Server Running\nIP: {self.get_local_ip()}\nPort: {self.server_port}\nClients: {len(self.authenticated_clients)}"
        else:
            status = "Server: Not Running"

        if self.tray_icon:
            self.tray_icon.notify(status, "Server Status")

    def show_client_status(self, icon=None, item=None):
        """Show client status notification"""
        if self.client_connected and self.client_authenticated:
            status = f"Connected to:\n{self.client_host}:{self.client_port}\nResolution: {self.remote_width}x{self.remote_height}"
        else:
            status = "Client: Not Connected"

        if self.tray_icon:
            self.tray_icon.notify(status, "Client Status")

    def on_minimize_to_tray(self):
        """Minimize to system tray instead of closing"""
        self.is_minimized_to_tray = True
        self.root.withdraw()

        # Start tray icon if not already running
        if self.tray_icon and not self.tray_icon._running:
            threading.Thread(target=self.tray_icon.run, daemon=True).start()

        # Show notification
        if self.tray_icon:
            mode = "Server" if self.server_running else "Client" if self.client_connected else "Idle"
            self.tray_icon.notify("Application minimized to tray\nDouble-click icon to restore",
                                  f"P2P Remote Control - {mode}")

    def quit_application(self, icon=None, item=None):
        """Completely quit the application"""
        # Stop tray icon
        if self.tray_icon:
            self.tray_icon.stop()

        # Stop server/client
        if self.server_running:
            self.stop_server()
        if self.client_connected:
            self.stop_client()
        if self.recording:
            self.stop_recording()

        # Destroy window
        self.root.quit()
        self.root.destroy()

    def setup_connection_tab(self):
        """Setup connection and configuration tab"""
        tab = ttk.Frame(self.notebook)
        self.notebook.add(tab, text="Connection")

        # Main container
        container = tk.Frame(tab, bg='#f0f0f0')
        container.pack(fill=tk.BOTH, expand=True, padx=20, pady=20)

        # Title
        title = tk.Label(container, text="P2P Remote Control",
                         font=('Arial', 24, 'bold'), bg='#f0f0f0')
        title.pack(pady=10)

        # Mode Selection
        mode_frame = tk.LabelFrame(container, text="Select Mode",
                                   font=('Arial', 12, 'bold'),
                                   bg='#f0f0f0', padx=20, pady=15)
        mode_frame.pack(pady=10, fill=tk.X)

        server_rb = tk.Radiobutton(mode_frame, text="Server Mode (Share My Screen)",
                                   variable=self.mode_var, value="server",
                                   font=('Arial', 11), bg='#f0f0f0',
                                   command=self.on_mode_change)
        server_rb.pack(anchor=tk.W, pady=5)

        client_rb = tk.Radiobutton(mode_frame, text="Client Mode (Control Remote Screen)",
                                   variable=self.mode_var, value="client",
                                   font=('Arial', 11), bg='#f0f0f0',
                                   command=self.on_mode_change)
        client_rb.pack(anchor=tk.W, pady=5)

        # Server Configuration
        self.server_config = tk.LabelFrame(container, text="Server Configuration",
                                           font=('Arial', 12, 'bold'),
                                           bg='#f0f0f0', padx=20, pady=15)
        self.server_config.pack(pady=10, fill=tk.X)

        # Server port
        port_frame = tk.Frame(self.server_config, bg='#f0f0f0')
        port_frame.pack(fill=tk.X, pady=5)
        tk.Label(port_frame, text="Port:", font=('Arial', 10),
                 bg='#f0f0f0', width=15, anchor=tk.W).pack(side=tk.LEFT)
        self.server_port_entry = tk.Entry(port_frame, font=('Arial', 10), width=10)
        self.server_port_entry.insert(0, "8765")
        self.server_port_entry.pack(side=tk.LEFT, padx=5)

        # Server password
        pass_frame = tk.Frame(self.server_config, bg='#f0f0f0')
        pass_frame.pack(fill=tk.X, pady=5)
        tk.Label(pass_frame, text="Password:", font=('Arial', 10),
                 bg='#f0f0f0', width=15, anchor=tk.W).pack(side=tk.LEFT)
        self.server_pass_entry = tk.Entry(pass_frame, font=('Arial', 10),
                                          show='*', width=30)
        self.server_pass_entry.insert(0, "admin123")
        self.server_pass_entry.pack(side=tk.LEFT, padx=5)

        # Server IP display
        ip_frame = tk.Frame(self.server_config, bg='#f0f0f0')
        ip_frame.pack(fill=tk.X, pady=5)
        tk.Label(ip_frame, text="Your IP:", font=('Arial', 10),
                 bg='#f0f0f0', width=15, anchor=tk.W).pack(side=tk.LEFT)
        self.server_ip_label = tk.Label(ip_frame, text=self.get_local_ip(),
                                        font=('Arial', 10, 'bold'),
                                        bg='#f0f0f0', fg='#2196F3')
        self.server_ip_label.pack(side=tk.LEFT, padx=5)
        tk.Button(ip_frame, text="Copy", command=self.copy_server_ip,
                  bg='#4CAF50', fg='white', font=('Arial', 9)).pack(side=tk.LEFT, padx=5)

        # Audio toggle
        audio_check = tk.Checkbutton(self.server_config, text="Enable Audio Streaming",
                                     variable=self.audio_enabled, font=('Arial', 10),
                                     bg='#f0f0f0')
        audio_check.pack(anchor=tk.W, pady=5)

        # Client Configuration
        self.client_config = tk.LabelFrame(container, text="Client Configuration",
                                           font=('Arial', 12, 'bold'),
                                           bg='#f0f0f0', padx=20, pady=15)
        self.client_config.pack(pady=10, fill=tk.X)
        self.client_config.pack_forget()  # Hidden by default

        # Client host
        host_frame = tk.Frame(self.client_config, bg='#f0f0f0')
        host_frame.pack(fill=tk.X, pady=5)
        tk.Label(host_frame, text="Server IP:", font=('Arial', 10),
                 bg='#f0f0f0', width=15, anchor=tk.W).pack(side=tk.LEFT)
        self.client_host_entry = tk.Entry(host_frame, font=('Arial', 10), width=30)
        self.client_host_entry.pack(side=tk.LEFT, padx=5)

        # Client port
        cport_frame = tk.Frame(self.client_config, bg='#f0f0f0')
        cport_frame.pack(fill=tk.X, pady=5)
        tk.Label(cport_frame, text="Port:", font=('Arial', 10),
                 bg='#f0f0f0', width=15, anchor=tk.W).pack(side=tk.LEFT)
        self.client_port_entry = tk.Entry(cport_frame, font=('Arial', 10), width=10)
        self.client_port_entry.insert(0, "8765")
        self.client_port_entry.pack(side=tk.LEFT, padx=5)

        # Client password
        cpass_frame = tk.Frame(self.client_config, bg='#f0f0f0')
        cpass_frame.pack(fill=tk.X, pady=5)
        tk.Label(cpass_frame, text="Password:", font=('Arial', 10),
                 bg='#f0f0f0', width=15, anchor=tk.W).pack(side=tk.LEFT)
        self.client_pass_entry = tk.Entry(cpass_frame, font=('Arial', 10),
                                          show='*', width=30)
        self.client_pass_entry.pack(side=tk.LEFT, padx=5)

        # Start/Stop button
        self.start_stop_btn = tk.Button(container, text="Start Server",
                                        command=self.toggle_connection,
                                        font=('Arial', 14, 'bold'),
                                        bg='#4CAF50', fg='white',
                                        padx=40, pady=15)
        self.start_stop_btn.pack(pady=20)

        # Status display
        self.status_label = tk.Label(container, text="Status: Ready",
                                     font=('Arial', 11), bg='#f0f0f0')
        self.status_label.pack(pady=10)

    def setup_viewer_tab(self):
        """Setup remote screen viewer tab"""
        tab = ttk.Frame(self.notebook)
        self.notebook.add(tab, text="Remote Viewer")

        # Control panel
        control_frame = tk.Frame(tab, bg='#2b2b2b', pady=5)
        control_frame.pack(fill=tk.X, side=tk.TOP)
        quality_slider = tk.Scale(control_frame, from_=10, to=100,
                                  orient=tk.HORIZONTAL, variable=self.quality_var,
                                  bg='#2b2b2b', fg='white',
                                  highlightthickness=0, width=10, length=150)
        quality_slider.pack(side=tk.LEFT, padx=5)

        # FPS slider
        tk.Label(control_frame, text="FPS:", bg='#2b2b2b',
                 fg='white', font=('Arial', 9)).pack(side=tk.LEFT, padx=5)
        self.fps_var = tk.IntVar(value=20)
        fps_slider = tk.Scale(control_frame, from_=5, to=30,
                              orient=tk.HORIZONTAL, variable=self.fps_var,
                              bg='#2b2b2b', fg='white',
                              highlightthickness=0, width=10, length=150)
        fps_slider.pack(side=tk.LEFT, padx=5)

        # Canvas for display
        self.canvas_frame = tk.Frame(tab, bg='black')
        self.canvas_frame.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

        self.canvas = tk.Canvas(self.canvas_frame, bg='black', highlightthickness=0)
        self.canvas.pack(fill=tk.BOTH, expand=True)

        # Bind events
        self.canvas.bind('<Motion>', self.on_mouse_move)
        self.canvas.bind('<Button-1>', self.on_left_click)
        self.canvas.bind('<ButtonRelease-1>', self.on_left_release)
        self.canvas.bind('<Button-3>', self.on_right_click)
        self.canvas.bind('<ButtonRelease-3>', self.on_right_release)
        self.canvas.bind('<MouseWheel>', self.on_scroll)
        self.canvas.bind('<KeyPress>', self.on_key_press)
        self.canvas.bind('<KeyRelease>', self.on_key_release)

        # Info bar
        self.viewer_info = tk.Label(tab, text="Not connected",
                                    bg='#2b2b2b', fg='white',
                                    font=('Arial', 9), pady=3)
        self.viewer_info.pack(fill=tk.X, side=tk.BOTTOM)

    def setup_recording_tab(self):
        """Setup recording configuration tab"""
        tab = ttk.Frame(self.notebook)
        self.notebook.add(tab, text="Recording")

        container = tk.Frame(tab, bg='#f0f0f0')
        container.pack(fill=tk.BOTH, expand=True, padx=20, pady=20)

        # Title
        tk.Label(container, text="Screen Recording",
                 font=('Arial', 18, 'bold'), bg='#f0f0f0').pack(pady=10)

        # Recording controls
        control_frame = tk.LabelFrame(container, text="Controls",
                                      font=('Arial', 12, 'bold'),
                                      bg='#f0f0f0', padx=20, pady=15)
        control_frame.pack(pady=10, fill=tk.X)

        # Output path
        path_frame = tk.Frame(control_frame, bg='#f0f0f0')
        path_frame.pack(fill=tk.X, pady=5)
        tk.Label(path_frame, text="Save Location:", font=('Arial', 10),
                 bg='#f0f0f0', width=15, anchor=tk.W).pack(side=tk.LEFT)
        self.record_path_entry = tk.Entry(path_frame, font=('Arial', 10),
                                          textvariable=self.record_path_var, width=40)
        self.record_path_entry.pack(side=tk.LEFT, padx=5)
        tk.Button(path_frame, text="Browse", command=self.browse_record_path,
                  bg='#2196F3', fg='white').pack(side=tk.LEFT, padx=5)

        # Record audio option
        audio_check = tk.Checkbutton(control_frame, text="Record Audio",
                                     variable=self.record_audio_var,
                                     font=('Arial', 10), bg='#f0f0f0')
        audio_check.pack(anchor=tk.W, pady=5)

        # Start/Stop recording button
        self.record_btn = tk.Button(control_frame, text="Start Recording",
                                    command=self.toggle_recording,
                                    font=('Arial', 12, 'bold'),
                                    bg='#f44336', fg='white',
                                    padx=30, pady=10, state=tk.DISABLED)
        self.record_btn.pack(pady=15)

        # Recording status
        self.record_status = tk.Label(control_frame, text="Status: Not Recording",
                                      font=('Arial', 10), bg='#f0f0f0')
        self.record_status.pack(pady=5)

        self.record_time_label = tk.Label(control_frame, text="Duration: 00:00:00",
                                          font=('Arial', 10, 'bold'), bg='#f0f0f0')
        self.record_time_label.pack(pady=5)

    def setup_console_tab(self):
        """Setup console log tab"""
        tab = ttk.Frame(self.notebook)
        self.notebook.add(tab, text="Console")

        # Console text area
        self.console = scrolledtext.ScrolledText(tab, height=30,
                                                 bg='#1e1e1e', fg='#00ff00',
                                                 font=('Courier', 9),
                                                 state=tk.DISABLED)
        self.console.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

        # Clear button
        clear_btn = tk.Button(tab, text="Clear Console",
                              command=self.clear_console,
                              bg='#f44336', fg='white')
        clear_btn.pack(pady=5)

        self.log("Application started")

    def on_mode_change(self):
        """Handle mode change between server and client"""
        mode = self.mode_var.get()
        if mode == "server":
            self.client_config.pack_forget()
            self.server_config.pack(pady=10, fill=tk.X)
            self.start_stop_btn.config(text="Start Server")
        else:
            self.server_config.pack_forget()
            self.client_config.pack(pady=10, fill=tk.X)
            self.start_stop_btn.config(text="Connect to Server")

    def get_local_ip(self):
        """Get local IP address"""
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            s.close()
            return ip
        except:
            return "Unable to detect"

    def copy_server_ip(self):
        """Copy server IP to clipboard"""
        ip = self.server_ip_label.cget("text")
        self.root.clipboard_clear()
        self.root.clipboard_append(ip)
        messagebox.showinfo("Copied", f"IP address {ip} copied to clipboard!")

    def browse_record_path(self):
        """Browse for recording save location"""
        filename = filedialog.asksaveasfilename(
            defaultextension=".avi",
            filetypes=[("AVI files", "*.avi"), ("MP4 files", "*.mp4"), ("All files", "*.*")]
        )
        if filename:
            self.record_path_var.set(filename)

    def log(self, message):
        """Add message to console"""
        timestamp = datetime.now().strftime("%H:%M:%S")
        log_msg = f"[{timestamp}] {message}\n"
        self.console.config(state=tk.NORMAL)
        self.console.insert(tk.END, log_msg)
        self.console.see(tk.END)
        self.console.config(state=tk.DISABLED)
        print(log_msg.strip())

    def clear_console(self):
        """Clear console log"""
        self.console.config(state=tk.NORMAL)
        self.console.delete(1.0, tk.END)
        self.console.config(state=tk.DISABLED)

    def toggle_connection(self):
        """Toggle server/client connection"""
        mode = self.mode_var.get()

        if mode == "server":
            if not self.server_running:
                self.start_server()
            else:
                self.stop_server()
        else:
            if not self.client_connected:
                self.start_client()
            else:
                self.stop_client()

    def start_server(self):
        """Start server mode"""
        try:
            self.server_port = int(self.server_port_entry.get())
            self.password = self.server_pass_entry.get()

            if not self.password:
                messagebox.showerror("Error", "Password cannot be empty!")
                return

            self.server_running = True
            self.start_stop_btn.config(text="Stop Server", bg='#f44336')
            self.status_label.config(text=f"Status: Server Running on {self.get_local_ip()}:{self.server_port}")
            self.record_btn.config(state=tk.NORMAL)

            # Start server in background thread
            threading.Thread(target=self.run_server, daemon=True).start()

            # Start audio capture if enabled
            if self.audio_enabled.get():
                self.start_audio_capture()

            self.log(f"Server started on port {self.server_port}")

        except ValueError:
            messagebox.showerror("Error", "Invalid port number!")
        except Exception as e:
            messagebox.showerror("Error", f"Failed to start server: {e}")
            self.log(f"Error starting server: {e}")

    def stop_server(self):
        """Stop server mode"""
        self.server_running = False
        self.start_stop_btn.config(text="Start Server", bg='#4CAF50')
        self.status_label.config(text="Status: Server Stopped")
        self.record_btn.config(state=tk.DISABLED)

        if self.recording:
            self.stop_recording()

        self.stop_audio_capture()
        self.log("Server stopped")

    def start_client(self):
        """Start client mode"""
        try:
            self.client_host = self.client_host_entry.get()
            self.client_port = int(self.client_port_entry.get())
            self.password = self.client_pass_entry.get()

            if not self.client_host or not self.password:
                messagebox.showerror("Error", "Host and password cannot be empty!")
                return

            self.client_running = True
            self.start_stop_btn.config(text="Disconnect", bg='#f44336')
            self.status_label.config(text=f"Status: Connecting to {self.client_host}:{self.client_port}...")
            self.record_btn.config(state=tk.NORMAL)

            # Switch to viewer tab
            self.notebook.select(1)

            # Start client in background thread
            threading.Thread(target=self.run_client, daemon=True).start()

            # Start audio player if enabled
            if self.audio_enabled.get():
                self.start_audio_player()

            self.log(f"Connecting to {self.client_host}:{self.client_port}")

        except ValueError:
            messagebox.showerror("Error", "Invalid port number!")
        except Exception as e:
            messagebox.showerror("Error", f"Failed to connect: {e}")
            self.log(f"Error connecting: {e}")

    def stop_client(self):
        """Stop client mode"""
        self.client_running = False
        self.client_connected = False
        self.client_authenticated = False
        self.start_stop_btn.config(text="Connect to Server", bg='#4CAF50')
        self.status_label.config(text="Status: Disconnected")
        self.viewer_info.config(text="Disconnected")
        self.record_btn.config(state=tk.DISABLED)

        if self.recording:
            self.stop_recording()

        self.stop_audio_player()
        self.log("Disconnected from server")

    # ==================== SERVER METHODS ====================

    def run_server(self):
        """Run server event loop"""
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self.server_handler())
        except Exception as e:
            self.log(f"Server error: {e}")
        finally:
            loop.close()

    async def server_handler(self):
        """Handle server connections"""
        async with websockets.serve(self.handle_client, self.server_host,
                                    self.server_port, max_size=20 * 1024 * 1024):
            self.log(f"Server listening on {self.server_host}:{self.server_port}")
            while self.server_running:
                await asyncio.sleep(0.1)

    async def handle_client(self, websocket, path):
        """Handle individual client connection"""
        client_addr = websocket.remote_address
        self.log(f"New connection from {client_addr}")
        authenticated = False

        try:
            async for message in websocket:
                data = json.loads(message)
                action = data.get('action')

                if action == 'auth':
                    password = data.get('password', '')
                    if self.authenticate(password):
                        authenticated = True
                        self.authenticated_clients.add(websocket)
                        await websocket.send(json.dumps({
                            'status': 'authenticated',
                            'screen_width': self.screen_width,
                            'screen_height': self.screen_height
                        }))
                        self.log(f"Client {client_addr} authenticated")
                    else:
                        await websocket.send(json.dumps({'status': 'auth_failed'}))
                        await websocket.close()
                        return

                if not authenticated:
                    continue

                if action == 'get_frame':
                    img_data = self.capture_screen(quality=data.get('quality', 70))
                    if img_data:
                        response = {'type': 'frame', 'data': img_data}

                        # Add audio if available
                        if self.audio_enabled.get() and not self.audio_queue.empty():
                            try:
                                audio_data = self.audio_queue.get_nowait()
                                response['audio'] = base64.b64encode(audio_data).decode('utf-8')
                            except:
                                pass

                        await websocket.send(json.dumps(response))

                elif action == 'mouse':
                    self.handle_mouse_event(data)

                elif action == 'keyboard':
                    self.handle_keyboard_event(data)

        except websockets.exceptions.ConnectionClosed:
            self.log(f"Client {client_addr} disconnected")
        except Exception as e:
            self.log(f"Error handling client: {e}")
        finally:
            if websocket in self.authenticated_clients:
                self.authenticated_clients.remove(websocket)

    def authenticate(self, password):
        """Authenticate client"""
        return hashlib.sha256(password.encode()).hexdigest() == \
            hashlib.sha256(self.password.encode()).hexdigest()

    def capture_screen(self, quality=70):
        """Capture screen and return compressed JPEG"""
        try:
            monitor = self.screen_capture.monitors[1]
            screenshot = self.screen_capture.grab(monitor)
            img = Image.frombytes('RGB', screenshot.size, screenshot.rgb)

            # Resize for performance
            img = img.resize((1280, 720), Image.LANCZOS)

            # Save for recording if active
            if self.recording:
                self.write_video_frame(img)

            # Compress to JPEG
            buffer = io.BytesIO()
            img.save(buffer, format='JPEG', quality=quality, optimize=True)
            img_bytes = buffer.getvalue()
            return base64.b64encode(img_bytes).decode('utf-8')

        except Exception as e:
            self.log(f"Screen capture error: {e}")
            return None

    def handle_mouse_event(self, data):
        """Handle mouse events"""
        try:
            event_type = data.get('type')

            if event_type == 'move':
                x = int(data['x'] * self.screen_width / data.get('client_width', self.screen_width))
                y = int(data['y'] * self.screen_height / data.get('client_height', self.screen_height))
                self.mouse_controller.position = (x, y)

            elif event_type == 'click':
                button = mouse.Button.left if data.get('button') == 'left' else mouse.Button.right
                action = data.get('action_type', 'click')

                if action == 'press':
                    self.mouse_controller.press(button)
                elif action == 'release':
                    self.mouse_controller.release(button)

            elif event_type == 'scroll':
                dy = data.get('dy', 0)
                self.mouse_controller.scroll(0, dy)

        except Exception as e:
            self.log(f"Mouse event error: {e}")

    def handle_keyboard_event(self, data):
        """Handle keyboard events"""
        try:
            event_type = data.get('type')
            key_char = data.get('key', '')

            special_keys = {
                'enter': keyboard.Key.enter, 'backspace': keyboard.Key.backspace,
                'tab': keyboard.Key.tab, 'escape': keyboard.Key.esc,
                'space': keyboard.Key.space, 'shift': keyboard.Key.shift,
                'ctrl': keyboard.Key.ctrl, 'alt': keyboard.Key.alt,
                'delete': keyboard.Key.delete,
            }

            if event_type == 'press':
                if len(key_char) == 1:
                    self.keyboard_controller.press(key_char)
                elif key_char.lower() in special_keys:
                    self.keyboard_controller.press(special_keys[key_char.lower()])

            elif event_type == 'release':
                if len(key_char) == 1:
                    self.keyboard_controller.release(key_char)
                elif key_char.lower() in special_keys:
                    self.keyboard_controller.release(special_keys[key_char.lower()])

        except Exception as e:
            self.log(f"Keyboard event error: {e}")

    # ==================== CLIENT METHODS ====================

    def run_client(self):
        """Run client event loop"""
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self.client_loop = loop
        try:
            loop.run_until_complete(self.client_handler())
        except Exception as e:
            self.log(f"Client error: {e}")
            self.root.after(0, self.stop_client)
        finally:
            loop.close()

    async def client_handler(self):
        """Handle client connection"""
        try:
            uri = f"ws://{self.client_host}:{self.client_port}"
            self.log(f"Connecting to {uri}")

            async with websockets.connect(uri, max_size=20 * 1024 * 1024,
                                          ping_interval=20) as websocket:
                self.client_websocket = websocket
                self.client_connected = True

                # Authenticate
                await self.client_authenticate()

                if not self.client_authenticated:
                    self.log("Authentication failed")
                    self.root.after(0, lambda: messagebox.showerror("Error", "Authentication failed!"))
                    return

                self.log("Successfully connected and authenticated")
                self.root.after(0, lambda: self.status_label.config(
                    text=f"Status: Connected to {self.client_host}:{self.client_port}"))
                self.root.after(0, lambda: self.viewer_info.config(
                    text=f"Connected to {self.client_host} | Resolution: {self.remote_width}x{self.remote_height}"))

                # Start receiving frames
                await self.receive_frames()

        except Exception as e:
            self.log(f"Connection error: {e}")
            self.root.after(0, lambda: messagebox.showerror("Error", f"Connection failed: {e}"))

    async def client_authenticate(self):
        """Authenticate with server"""
        try:
            auth_msg = json.dumps({'action': 'auth', 'password': self.password})
            await self.client_websocket.send(auth_msg)

            response = await asyncio.wait_for(self.client_websocket.recv(), timeout=10)
            data = json.loads(response)

            if data.get('status') == 'authenticated':
                self.client_authenticated = True
                self.remote_width = data.get('screen_width', 1920)
                self.remote_height = data.get('screen_height', 1080)
            else:
                self.client_authenticated = False

        except Exception as e:
            self.log(f"Authentication error: {e}")
            self.client_authenticated = False

    async def receive_frames(self):
        """Receive frames from server"""
        while self.client_running and self.client_authenticated:
            try:
                request = json.dumps({
                    'action': 'get_frame',
                    'quality': self.quality_var.get()
                })
                await self.client_websocket.send(request)

                response = await asyncio.wait_for(self.client_websocket.recv(), timeout=5.0)
                data = json.loads(response)

                if data.get('type') == 'frame':
                    img_data = data['data']
                    self.root.after(0, lambda: self.display_frame(img_data))

                    # Handle audio if present
                    if 'audio' in data and self.audio_enabled.get():
                        audio_data = base64.b64decode(data['audio'])
                        if self.audio_player:
                            try:
                                self.audio_queue.put_nowait(audio_data)
                            except:
                                pass

                await asyncio.sleep(1.0 / self.fps_var.get())

            except asyncio.TimeoutError:
                self.log("Frame timeout")
            except Exception as e:
                self.log(f"Frame receive error: {e}")
                break

    def display_frame(self, img_base64):
        """Display received frame"""
        try:
            img_bytes = base64.b64decode(img_base64)
            img = Image.open(io.BytesIO(img_bytes))

            # Save for recording if active
            if self.recording:
                self.write_video_frame(img)

            # Resize to fit canvas
            canvas_width = self.canvas.winfo_width()
            canvas_height = self.canvas.winfo_height()

            if canvas_width > 1 and canvas_height > 1:
                img = img.resize((canvas_width, canvas_height), Image.LANCZOS)

            photo = ImageTk.PhotoImage(img)
            self.canvas.delete("all")
            self.canvas.create_image(0, 0, anchor=tk.NW, image=photo)
            self.current_frame = photo

        except Exception as e:
            self.log(f"Display error: {e}")

    def scale_coordinates(self, x, y):
        """Scale canvas coordinates to remote screen"""
        canvas_width = max(self.canvas.winfo_width(), 1)
        canvas_height = max(self.canvas.winfo_height(), 1)

        remote_x = int(x * self.remote_width / canvas_width)
        remote_y = int(y * self.remote_height / canvas_height)
        return remote_x, remote_y

    async def send_event(self, event_data):
        """Send event to server"""
        if self.client_authenticated and self.client_websocket:
            try:
                await self.client_websocket.send(json.dumps(event_data))
            except Exception as e:
                self.log(f"Send event error: {e}")

    # Mouse event handlers
    def on_mouse_move(self, event):
        if not self.client_authenticated:
            return
        x, y = self.scale_coordinates(event.x, event.y)
        event_data = {
            'action': 'mouse', 'type': 'move', 'x': x, 'y': y,
            'client_width': self.canvas.winfo_width(),
            'client_height': self.canvas.winfo_height()
        }
        asyncio.run_coroutine_threadsafe(self.send_event(event_data), self.client_loop)

    def on_left_click(self, event):
        if not self.client_authenticated:
            return
        self.canvas.focus_set()
        x, y = self.scale_coordinates(event.x, event.y)
        event_data = {
            'action': 'mouse', 'type': 'click', 'button': 'left',
            'action_type': 'press', 'x': x, 'y': y,
            'client_width': self.canvas.winfo_width(),
            'client_height': self.canvas.winfo_height()
        }
        asyncio.run_coroutine_threadsafe(self.send_event(event_data), self.client_loop)

    def on_left_release(self, event):
        if not self.client_authenticated:
            return
        event_data = {'action': 'mouse', 'type': 'click', 'button': 'left', 'action_type': 'release'}
        asyncio.run_coroutine_threadsafe(self.send_event(event_data), self.client_loop)

    def on_right_click(self, event):
        if not self.client_authenticated:
            return
        x, y = self.scale_coordinates(event.x, event.y)
        event_data = {
            'action': 'mouse', 'type': 'click', 'button': 'right',
            'action_type': 'press', 'x': x, 'y': y,
            'client_width': self.canvas.winfo_width(),
            'client_height': self.canvas.winfo_height()
        }
        asyncio.run_coroutine_threadsafe(self.send_event(event_data), self.client_loop)

    def on_right_release(self, event):
        if not self.client_authenticated:
            return
        event_data = {'action': 'mouse', 'type': 'click', 'button': 'right', 'action_type': 'release'}
        asyncio.run_coroutine_threadsafe(self.send_event(event_data), self.client_loop)

    def on_scroll(self, event):
        if not self.client_authenticated:
            return
        event_data = {'action': 'mouse', 'type': 'scroll', 'dx': 0, 'dy': event.delta // 120}
        asyncio.run_coroutine_threadsafe(self.send_event(event_data), self.client_loop)

    def on_key_press(self, event):
        if not self.client_authenticated:
            return
        key = event.char if event.char else event.keysym
        event_data = {'action': 'keyboard', 'type': 'press', 'key': key}
        asyncio.run_coroutine_threadsafe(self.send_event(event_data), self.client_loop)

    def on_key_release(self, event):
        if not self.client_authenticated:
            return
        key = event.char if event.char else event.keysym
        event_data = {'action': 'keyboard', 'type': 'release', 'key': key}
        asyncio.run_coroutine_threadsafe(self.send_event(event_data), self.client_loop)

    # ==================== RECORDING METHODS ====================

    def toggle_recording(self):
        """Toggle screen recording"""
        if not self.recording:
            self.start_recording()
        else:
            self.stop_recording()

    def start_recording(self):
        """Start screen recording"""
        try:
            output_path = self.record_path_var.get()
            if not output_path:
                messagebox.showerror("Error", "Please specify output file!")
                return

            fourcc = cv2.VideoWriter_fourcc(*'XVID')
            self.video_writer = cv2.VideoWriter(output_path, fourcc, 20.0, (1280, 720))

            self.recording = True
            self.record_start_time = time.time()
            self.audio_frames = []

            self.record_btn.config(text="Stop Recording", bg='#4CAF50')
            self.record_status.config(text="Status: Recording...")

            # Start audio recording if enabled
            if self.record_audio_var.get():
                self.start_audio_recording()

            # Update recording time
            self.update_recording_time()

            self.log(f"Recording started: {output_path}")

        except Exception as e:
            messagebox.showerror("Error", f"Failed to start recording: {e}")
            self.log(f"Recording error: {e}")

    def stop_recording(self):
        """Stop screen recording"""
        try:
            self.recording = False

            if self.video_writer:
                self.video_writer.release()
                self.video_writer = None

            self.record_btn.config(text="Start Recording", bg='#f44336')
            self.record_status.config(text="Status: Not Recording")

            # Stop audio recording
            self.stop_audio_recording()

            # Save audio file if we have frames
            if self.audio_frames and self.record_audio_var.get():
                output_path = self.record_path_var.get()
                audio_path = output_path.rsplit('.', 1)[0] + '_audio.wav'
                self.save_audio_file(audio_path)
                self.log(f"Audio saved: {audio_path}")

            self.log("Recording stopped")
            messagebox.showinfo("Success", "Recording saved successfully!")

        except Exception as e:
            self.log(f"Stop recording error: {e}")

    def write_video_frame(self, img):
        """Write frame to video file"""
        try:
            if self.video_writer and self.recording:
                # Convert PIL image to OpenCV format
                frame = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)
                # Ensure correct size
                frame = cv2.resize(frame, (1280, 720))
                self.video_writer.write(frame)
        except Exception as e:
            self.log(f"Write frame error: {e}")

    def update_recording_time(self):
        """Update recording duration display"""
        if self.recording:
            elapsed = int(time.time() - self.record_start_time)
            hours = elapsed // 3600
            minutes = (elapsed % 3600) // 60
            seconds = elapsed % 60
            time_str = f"Duration: {hours:02d}:{minutes:02d}:{seconds:02d}"
            self.record_time_label.config(text=time_str)
            self.root.after(1000, self.update_recording_time)
        else:
            self.record_time_label.config(text="Duration: 00:00:00")

    # ==================== AUDIO METHODS ====================

    def start_audio_capture(self):
        """Start capturing system audio"""
        try:
            self.audio_capture = pyaudio.PyAudio()
            self.audio_stream = self.audio_capture.open(
                format=pyaudio.paInt16,
                channels=2,
                rate=44100,
                input=True,
                frames_per_buffer=1024,
                stream_callback=self.audio_capture_callback
            )
            self.audio_stream.start_stream()
            self.log("Audio capture started")
        except Exception as e:
            self.log(f"Audio capture error: {e}")

    def stop_audio_capture(self):
        """Stop audio capture"""
        try:
            if self.audio_stream:
                self.audio_stream.stop_stream()
                self.audio_stream.close()
            if self.audio_capture:
                self.audio_capture.terminate()
            self.log("Audio capture stopped")
        except Exception as e:
            self.log(f"Stop audio capture error: {e}")

    def audio_capture_callback(self, in_data, frame_count, time_info, status):
        """Callback for audio capture"""
        if self.audio_enabled.get():
            try:
                self.audio_queue.put_nowait(in_data)
            except:
                pass
        return (in_data, pyaudio.paContinue)

    def start_audio_player(self):
        """Start audio playback"""
        try:
            self.audio_player = pyaudio.PyAudio()
            self.audio_playback_stream = self.audio_player.open(
                format=pyaudio.paInt16,
                channels=2,
                rate=44100,
                output=True,
                frames_per_buffer=1024,
                stream_callback=self.audio_playback_callback
            )
            self.audio_playback_stream.start_stream()
            self.log("Audio player started")
        except Exception as e:
            self.log(f"Audio player error: {e}")

    def stop_audio_player(self):
        """Stop audio playback"""
        try:
            if hasattr(self, 'audio_playback_stream') and self.audio_playback_stream:
                self.audio_playback_stream.stop_stream()
                self.audio_playback_stream.close()
            if self.audio_player:
                self.audio_player.terminate()
            self.log("Audio player stopped")
        except Exception as e:
            self.log(f"Stop audio player error: {e}")

    def audio_playback_callback(self, in_data, frame_count, time_info, status):
        """Callback for audio playback"""
        try:
            if not self.audio_queue.empty():
                data = self.audio_queue.get_nowait()
                return (data, pyaudio.paContinue)
        except:
            pass
        return (b'\x00' * frame_count * 4, pyaudio.paContinue)

    def start_audio_recording(self):
        """Start recording audio to file"""
        self.audio_recorder = pyaudio.PyAudio()
        self.audio_record_stream = self.audio_recorder.open(
            format=pyaudio.paInt16,
            channels=2,
            rate=44100,
            input=True,
            frames_per_buffer=1024,
            stream_callback=self.audio_record_callback
        )
        self.audio_record_stream.start_stream()

    def stop_audio_recording(self):
        """Stop audio recording"""
        try:
            if hasattr(self, 'audio_record_stream') and self.audio_record_stream:
                self.audio_record_stream.stop_stream()
                self.audio_record_stream.close()
            if hasattr(self, 'audio_recorder') and self.audio_recorder:
                self.audio_recorder.terminate()
        except Exception as e:
            self.log(f"Stop audio recording error: {e}")

    def audio_record_callback(self, in_data, frame_count, time_info, status):
        """Callback for audio recording"""
        if self.recording:
            self.audio_frames.append(in_data)
        return (in_data, pyaudio.paContinue)

    def save_audio_file(self, filename):
        """Save recorded audio to WAV file"""
        try:
            wf = wave.open(filename, 'wb')
            wf.setnchannels(2)
            wf.setsampwidth(2)
            wf.setframerate(44100)
            wf.writeframes(b''.join(self.audio_frames))
            wf.close()
        except Exception as e:
            self.log(f"Save audio error: {e}")

    # ==================== APPLICATION LIFECYCLE ====================

    def on_closing(self):
        """Handle application closing - now minimizes to tray"""
        self.on_minimize_to_tray()

    def run(self):
        """Run the application"""
        # Start tray icon in background
        threading.Thread(target=self.tray_icon.run, daemon=True).start()

        # Start GUI
        self.root.mainloop()


def main():
    print("=" * 60)
    print("UNIFIED P2P REMOTE CONTROL APPLICATION")
    print("=" * 60)
    print("Features:")
    print("  - Server & Client modes in one app")
    print("  - Screen recording with audio")
    print("  - Audio streaming")
    print("  - Full remote control")
    print("  - Internet connectivity support")
    print("=" * 60)

    app = UnifiedRemoteControl()
    app.run()


if __name__ == '__main__':
    main()