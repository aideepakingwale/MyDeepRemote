"""
P2P Screen Sharing and Remote Control - CLIENT (Controller)
This connects to the server and displays/controls the remote screen.

Requirements:
pip install opencv-python pillow pyautogui websockets numpy tkinter

Usage:
python client.py --host 192.168.1.100 --port 8765 --password your_secure_password
"""

import asyncio
import websockets
import json
import base64
import io
import argparse
import sys
from datetime import datetime
import threading
import tkinter as tk
from tkinter import messagebox, ttk
from PIL import Image, ImageTk
import numpy as np
import cv2


class RemoteControlClient:
    def __init__(self, host, port, password):
        self.host = host
        self.port = port
        self.password = password
        self.websocket = None
        self.connected = False
        self.authenticated = False
        self.running = False
        self.current_frame = None
        self.remote_width = 1920
        self.remote_height = 1080

        # GUI components
        self.root = tk.Tk()
        self.root.title("P2P Remote Control Client")
        self.root.protocol("WM_DELETE_WINDOW", self.on_closing)

        # Control variables
        self.quality_var = tk.IntVar(value=60)
        self.fps_var = tk.IntVar(value=15)
        self.status_var = tk.StringVar(value="Disconnected")

        self.setup_gui()

    def setup_gui(self):
        """Setup the GUI interface"""
        # Top control panel
        control_frame = tk.Frame(self.root, bg='#2b2b2b', padx=10, pady=5)
        control_frame.pack(fill=tk.X, side=tk.TOP)

        # Connection status
        status_label = tk.Label(control_frame, textvariable=self.status_var,
                                bg='#2b2b2b', fg='white', font=('Arial', 10, 'bold'))
        status_label.pack(side=tk.LEFT, padx=10)

        # Connect button
        self.connect_btn = tk.Button(control_frame, text="Connect",
                                     command=self.toggle_connection,
                                     bg='#4CAF50', fg='white', padx=20)
        self.connect_btn.pack(side=tk.LEFT, padx=5)

        # Quality slider
        tk.Label(control_frame, text="Quality:", bg='#2b2b2b', fg='white').pack(side=tk.LEFT, padx=5)
        quality_slider = tk.Scale(control_frame, from_=10, to=100,
                                  orient=tk.HORIZONTAL, variable=self.quality_var,
                                  bg='#2b2b2b', fg='white', highlightthickness=0)
        quality_slider.pack(side=tk.LEFT, padx=5)

        # FPS slider
        tk.Label(control_frame, text="FPS:", bg='#2b2b2b', fg='white').pack(side=tk.LEFT, padx=5)
        fps_slider = tk.Scale(control_frame, from_=1, to=30,
                              orient=tk.HORIZONTAL, variable=self.fps_var,
                              bg='#2b2b2b', fg='white', highlightthickness=0)
        fps_slider.pack(side=tk.LEFT, padx=5)

        # Main display canvas
        self.canvas_frame = tk.Frame(self.root, bg='black')
        self.canvas_frame.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

        self.canvas = tk.Canvas(self.canvas_frame, bg='black', highlightthickness=0)
        self.canvas.pack(fill=tk.BOTH, expand=True)

        # Bind mouse and keyboard events
        self.canvas.bind('<Motion>', self.on_mouse_move)
        self.canvas.bind('<Button-1>', self.on_left_click)
        self.canvas.bind('<ButtonRelease-1>', self.on_left_release)
        self.canvas.bind('<Button-3>', self.on_right_click)
        self.canvas.bind('<ButtonRelease-3>', self.on_right_release)
        self.canvas.bind('<MouseWheel>', self.on_scroll)
        self.canvas.bind('<KeyPress>', self.on_key_press)
        self.canvas.bind('<KeyRelease>', self.on_key_release)
        self.canvas.focus_set()

        # Info bar
        info_frame = tk.Frame(self.root, bg='#2b2b2b', pady=3)
        info_frame.pack(fill=tk.X, side=tk.BOTTOM)

        self.info_label = tk.Label(info_frame, text="Ready to connect",
                                   bg='#2b2b2b', fg='white', font=('Arial', 9))
        self.info_label.pack(side=tk.LEFT, padx=10)

        # Set minimum window size
        self.root.geometry("1280x720")
        self.root.minsize(800, 600)

    def get_timestamp(self):
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def toggle_connection(self):
        """Toggle connection to server"""
        if not self.connected:
            # Start connection
            self.running = True
            threading.Thread(target=self.start_async_loop, daemon=True).start()
            self.connect_btn.config(text="Disconnect", bg='#f44336')
        else:
            # Stop connection
            self.running = False
            self.connected = False
            self.authenticated = False
            if self.websocket:
                asyncio.run_coroutine_threadsafe(
                    self.websocket.close(),
                    self.loop
                )
            self.status_var.set("Disconnected")
            self.connect_btn.config(text="Connect", bg='#4CAF50')
            self.info_label.config(text="Disconnected from server")

    def start_async_loop(self):
        """Start asyncio event loop in separate thread"""
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_until_complete(self.connect_to_server())
        except Exception as e:
            print(f"Error in async loop: {e}")
            self.root.after(0, lambda: self.toggle_connection())

    async def connect_to_server(self):
        """Connect to remote server"""
        try:
            self.status_var.set("Connecting...")
            uri = f"ws://{self.host}:{self.port}"

            async with websockets.connect(uri, max_size=10 * 1024 * 1024) as websocket:
                self.websocket = websocket
                self.connected = True

                # Authenticate
                await self.authenticate()

                if not self.authenticated:
                    self.status_var.set("Authentication Failed")
                    messagebox.showerror("Authentication", "Invalid password!")
                    return

                self.status_var.set("Connected")
                self.info_label.config(text=f"Connected to {self.host}:{self.port}")

                # Start frame receiving loop
                await self.receive_frames()

        except Exception as e:
            print(f"[{self.get_timestamp()}] Connection error: {e}")
            self.status_var.set("Connection Failed")
            self.info_label.config(text=f"Error: {str(e)}")
            messagebox.showerror("Connection Error", f"Failed to connect:\n{str(e)}")

    async def authenticate(self):
        """Authenticate with server"""
        try:
            auth_msg = json.dumps({
                'action': 'auth',
                'password': self.password
            })
            await self.websocket.send(auth_msg)

            response = await self.websocket.recv()
            data = json.loads(response)

            if data.get('status') == 'authenticated':
                self.authenticated = True
                self.remote_width = data.get('screen_width', 1920)
                self.remote_height = data.get('screen_height', 1080)
                print(
                    f"[{self.get_timestamp()}] Authenticated. Remote screen: {self.remote_width}x{self.remote_height}")
            else:
                self.authenticated = False

        except Exception as e:
            print(f"[{self.get_timestamp()}] Authentication error: {e}")
            self.authenticated = False

    async def receive_frames(self):
        """Receive and display frames from server"""
        while self.running and self.authenticated:
            try:
                # Request frame
                request = json.dumps({
                    'action': 'get_frame',
                    'quality': self.quality_var.get()
                })
                await self.websocket.send(request)

                # Receive frame
                response = await asyncio.wait_for(self.websocket.recv(), timeout=5.0)
                data = json.loads(response)

                if data.get('type') == 'frame':
                    img_data = data['data']
                    self.display_frame(img_data)

                # Control FPS
                await asyncio.sleep(1.0 / self.fps_var.get())

            except asyncio.TimeoutError:
                print(f"[{self.get_timestamp()}] Frame receive timeout")
            except Exception as e:
                print(f"[{self.get_timestamp()}] Frame receive error: {e}")
                break

    def display_frame(self, img_base64):
        """Display received frame on canvas"""
        try:
            # Decode base64 image
            img_bytes = base64.b64decode(img_base64)
            img = Image.open(io.BytesIO(img_bytes))

            # Resize to fit canvas
            canvas_width = self.canvas.winfo_width()
            canvas_height = self.canvas.winfo_height()

            if canvas_width > 1 and canvas_height > 1:
                img = img.resize((canvas_width, canvas_height), Image.LANCZOS)

            # Convert to PhotoImage
            photo = ImageTk.PhotoImage(img)

            # Update canvas
            self.canvas.delete("all")
            self.canvas.create_image(0, 0, anchor=tk.NW, image=photo)
            self.current_frame = photo  # Keep reference

        except Exception as e:
            print(f"[{self.get_timestamp()}] Display error: {e}")

    def scale_coordinates(self, x, y):
        """Scale canvas coordinates to remote screen coordinates"""
        canvas_width = self.canvas.winfo_width()
        canvas_height = self.canvas.winfo_height()

        remote_x = int(x * self.remote_width / canvas_width)
        remote_y = int(y * self.remote_height / canvas_height)

        return remote_x, remote_y

    async def send_mouse_event(self, event_data):
        """Send mouse event to server"""
        if self.authenticated and self.websocket:
            try:
                await self.websocket.send(json.dumps(event_data))
            except Exception as e:
                print(f"[{self.get_timestamp()}] Mouse event error: {e}")

    async def send_keyboard_event(self, event_data):
        """Send keyboard event to server"""
        if self.authenticated and self.websocket:
            try:
                await self.websocket.send(json.dumps(event_data))
            except Exception as e:
                print(f"[{self.get_timestamp()}] Keyboard event error: {e}")

    def on_mouse_move(self, event):
        """Handle mouse movement"""
        if not self.authenticated:
            return
        x, y = self.scale_coordinates(event.x, event.y)
        event_data = {
            'action': 'mouse',
            'type': 'move',
            'x': x,
            'y': y,
            'client_width': self.canvas.winfo_width(),
            'client_height': self.canvas.winfo_height()
        }
        asyncio.run_coroutine_threadsafe(self.send_mouse_event(event_data), self.loop)

    def on_left_click(self, event):
        """Handle left mouse button press"""
        if not self.authenticated:
            return
        x, y = self.scale_coordinates(event.x, event.y)
        event_data = {
            'action': 'mouse',
            'type': 'click',
            'button': 'left',
            'action_type': 'press',
            'x': x,
            'y': y,
            'client_width': self.canvas.winfo_width(),
            'client_height': self.canvas.winfo_height()
        }
        asyncio.run_coroutine_threadsafe(self.send_mouse_event(event_data), self.loop)

    def on_left_release(self, event):
        """Handle left mouse button release"""
        if not self.authenticated:
            return
        event_data = {
            'action': 'mouse',
            'type': 'click',
            'button': 'left',
            'action_type': 'release'
        }
        asyncio.run_coroutine_threadsafe(self.send_mouse_event(event_data), self.loop)

    def on_right_click(self, event):
        """Handle right mouse button press"""
        if not self.authenticated:
            return
        x, y = self.scale_coordinates(event.x, event.y)
        event_data = {
            'action': 'mouse',
            'type': 'click',
            'button': 'right',
            'action_type': 'press',
            'x': x,
            'y': y,
            'client_width': self.canvas.winfo_width(),
            'client_height': self.canvas.winfo_height()
        }
        asyncio.run_coroutine_threadsafe(self.send_mouse_event(event_data), self.loop)

    def on_right_release(self, event):
        """Handle right mouse button release"""
        if not self.authenticated:
            return
        event_data = {
            'action': 'mouse',
            'type': 'click',
            'button': 'right',
            'action_type': 'release'
        }
        asyncio.run_coroutine_threadsafe(self.send_mouse_event(event_data), self.loop)

    def on_scroll(self, event):
        """Handle mouse scroll"""
        if not self.authenticated:
            return
        event_data = {
            'action': 'mouse',
            'type': 'scroll',
            'dx': 0,
            'dy': event.delta // 120  # Normalize scroll delta
        }
        asyncio.run_coroutine_threadsafe(self.send_mouse_event(event_data), self.loop)

    def on_key_press(self, event):
        """Handle key press"""
        if not self.authenticated:
            return
        key = event.char if event.char else event.keysym
        event_data = {
            'action': 'keyboard',
            'type': 'press',
            'key': key
        }
        asyncio.run_coroutine_threadsafe(self.send_keyboard_event(event_data), self.loop)

    def on_key_release(self, event):
        """Handle key release"""
        if not self.authenticated:
            return
        key = event.char if event.char else event.keysym
        event_data = {
            'action': 'keyboard',
            'type': 'release',
            'key': key
        }
        asyncio.run_coroutine_threadsafe(self.send_keyboard_event(event_data), self.loop)

    def on_closing(self):
        """Handle window closing"""
        self.running = False
        if self.websocket:
            try:
                asyncio.run_coroutine_threadsafe(self.websocket.close(), self.loop)
            except:
                pass
        self.root.destroy()

    def run(self):
        """Run the client GUI"""
        self.root.mainloop()


def main():
    parser = argparse.ArgumentParser(description='P2P Remote Control Client')
    parser.add_argument('--host', required=True, help='Server IP address')
    parser.add_argument('--port', type=int, default=8765, help='Server port')
    parser.add_argument('--password', default='admin', help='Authentication password')

    args = parser.parse_args()

    print("=" * 60)
    print("P2P SCREEN SHARING AND REMOTE CONTROL CLIENT")
    print("=" * 60)
    print(f"Connecting to: {args.host}:{args.port}")
    print("=" * 60)

    client = RemoteControlClient(args.host, args.port, args.password)
    client.run()


if __name__ == '__main__':
    main()