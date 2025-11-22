"""
P2P Screen Sharing and Remote Control - SERVER (Controlled Device)
This runs in the background and allows remote control from client.

Requirements:
pip install opencv-python pillow pyautogui pynput mss numpy websockets asyncio

Usage:
python server.py --port 8765 --password your_secure_password
"""

import asyncio
import websockets
import json
import base64
import io
import threading
import argparse
import sys
from datetime import datetime
import hashlib
import hmac

try:
    import mss
    import pyautogui
    from PIL import Image
    from pynput import mouse, keyboard
    import cv2
    import numpy as np
except ImportError as e:
    print(f"Missing required package: {e}")
    print("Install with: pip install opencv-python pillow pyautogui pynput mss numpy websockets")
    sys.exit(1)

# Disable PyAutoGUI failsafe
pyautogui.FAILSAFE = False


class RemoteControlServer:
    def __init__(self, host='0.0.0.0', port=8765, password='admin'):
        self.host = host
        self.port = port
        self.password_hash = hashlib.sha256(password.encode()).hexdigest()
        self.authenticated_clients = set()
        self.running = False
        self.screen_capture = mss.mss()
        self.mouse_controller = mouse.Controller()
        self.keyboard_controller = keyboard.Controller()
        self.screen_width, self.screen_height = pyautogui.size()

        print(f"[{self.get_timestamp()}] Server initialized")
        print(f"Screen resolution: {self.screen_width}x{self.screen_height}")

    def get_timestamp(self):
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def authenticate(self, password):
        """Authenticate client with password"""
        return hashlib.sha256(password.encode()).hexdigest() == self.password_hash

    def capture_screen(self, quality=60):
        """Capture screen and return compressed JPEG"""
        try:
            monitor = self.screen_capture.monitors[1]  # Primary monitor
            screenshot = self.screen_capture.grab(monitor)

            # Convert to PIL Image
            img = Image.frombytes('RGB', screenshot.size, screenshot.rgb)

            # Resize for better performance (optional)
            img = img.resize((1280, 720), Image.LANCZOS)

            # Compress to JPEG
            buffer = io.BytesIO()
            img.save(buffer, format='JPEG', quality=quality, optimize=True)
            img_bytes = buffer.getvalue()

            # Encode to base64
            img_base64 = base64.b64encode(img_bytes).decode('utf-8')
            return img_base64
        except Exception as e:
            print(f"[{self.get_timestamp()}] Screen capture error: {e}")
            return None

    def handle_mouse_event(self, data):
        """Handle mouse movement and clicks"""
        try:
            event_type = data.get('type')

            if event_type == 'move':
                # Scale coordinates from client resolution to server resolution
                x = int(data['x'] * self.screen_width / data.get('client_width', self.screen_width))
                y = int(data['y'] * self.screen_height / data.get('client_height', self.screen_height))
                self.mouse_controller.position = (x, y)

            elif event_type == 'click':
                button = mouse.Button.left if data.get('button') == 'left' else mouse.Button.right
                action = data.get('action', 'click')

                if action == 'press':
                    self.mouse_controller.press(button)
                elif action == 'release':
                    self.mouse_controller.release(button)
                elif action == 'click':
                    self.mouse_controller.click(button)

            elif event_type == 'scroll':
                dx = data.get('dx', 0)
                dy = data.get('dy', 0)
                self.mouse_controller.scroll(dx, dy)

        except Exception as e:
            print(f"[{self.get_timestamp()}] Mouse event error: {e}")

    def handle_keyboard_event(self, data):
        """Handle keyboard events"""
        try:
            event_type = data.get('type')
            key_char = data.get('key', '')

            if event_type == 'press':
                # Handle special keys
                if len(key_char) == 1:
                    self.keyboard_controller.press(key_char)
                else:
                    # Handle special keys like Enter, Backspace, etc.
                    special_keys = {
                        'enter': keyboard.Key.enter,
                        'backspace': keyboard.Key.backspace,
                        'tab': keyboard.Key.tab,
                        'escape': keyboard.Key.esc,
                        'space': keyboard.Key.space,
                        'shift': keyboard.Key.shift,
                        'ctrl': keyboard.Key.ctrl,
                        'alt': keyboard.Key.alt,
                        'delete': keyboard.Key.delete,
                    }
                    if key_char.lower() in special_keys:
                        self.keyboard_controller.press(special_keys[key_char.lower()])

            elif event_type == 'release':
                if len(key_char) == 1:
                    self.keyboard_controller.release(key_char)
                else:
                    special_keys = {
                        'enter': keyboard.Key.enter,
                        'backspace': keyboard.Key.backspace,
                        'tab': keyboard.Key.tab,
                        'escape': keyboard.Key.esc,
                        'space': keyboard.Key.space,
                        'shift': keyboard.Key.shift,
                        'ctrl': keyboard.Key.ctrl,
                        'alt': keyboard.Key.alt,
                        'delete': keyboard.Key.delete,
                    }
                    if key_char.lower() in special_keys:
                        self.keyboard_controller.release(special_keys[key_char.lower()])

            elif event_type == 'type':
                # Type a string
                self.keyboard_controller.type(key_char)

        except Exception as e:
            print(f"[{self.get_timestamp()}] Keyboard event error: {e}")

    async def handle_client(self, websocket, path):
        """Handle individual client connection"""
        client_addr = websocket.remote_address
        print(f"[{self.get_timestamp()}] New connection from {client_addr}")

        authenticated = False

        try:
            async for message in websocket:
                data = json.loads(message)
                action = data.get('action')

                # Authentication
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
                        print(f"[{self.get_timestamp()}] Client {client_addr} authenticated")
                    else:
                        await websocket.send(json.dumps({'status': 'auth_failed'}))
                        await websocket.close()
                        print(f"[{self.get_timestamp()}] Authentication failed for {client_addr}")
                        return

                if not authenticated:
                    continue

                # Handle requests
                if action == 'get_frame':
                    img_data = self.capture_screen(quality=data.get('quality', 60))
                    if img_data:
                        await websocket.send(json.dumps({
                            'type': 'frame',
                            'data': img_data
                        }))

                elif action == 'mouse':
                    self.handle_mouse_event(data)

                elif action == 'keyboard':
                    self.handle_keyboard_event(data)

                elif action == 'ping':
                    await websocket.send(json.dumps({'type': 'pong'}))

        except websockets.exceptions.ConnectionClosed:
            print(f"[{self.get_timestamp()}] Client {client_addr} disconnected")
        except Exception as e:
            print(f"[{self.get_timestamp()}] Error handling client: {e}")
        finally:
            if websocket in self.authenticated_clients:
                self.authenticated_clients.remove(websocket)

    async def start_server(self):
        """Start the WebSocket server"""
        self.running = True
        print(f"[{self.get_timestamp()}] Starting server on {self.host}:{self.port}")
        print(f"[{self.get_timestamp()}] Waiting for connections...")

        async with websockets.serve(self.handle_client, self.host, self.port,
                                    max_size=10 * 1024 * 1024,  # 10MB max message size
                                    ping_interval=20,
                                    ping_timeout=10):
            await asyncio.Future()  # Run forever

    def run(self):
        """Run the server"""
        try:
            asyncio.run(self.start_server())
        except KeyboardInterrupt:
            print(f"\n[{self.get_timestamp()}] Server shutting down...")
            self.running = False


def main():
    parser = argparse.ArgumentParser(description='P2P Remote Control Server')
    parser.add_argument('--host', default='0.0.0.0', help='Host to bind to')
    parser.add_argument('--port', type=int, default=8765, help='Port to listen on')
    parser.add_argument('--password', default='admin', help='Authentication password')

    args = parser.parse_args()

    print("=" * 60)
    print("P2P SCREEN SHARING AND REMOTE CONTROL SERVER")
    print("=" * 60)
    print(f"Host: {args.host}")
    print(f"Port: {args.port}")
    print(f"Password: {args.password}")
    print("=" * 60)
    print("\nPress Ctrl+C to stop the server")
    print("=" * 60)

    server = RemoteControlServer(args.host, args.port, args.password)
    server.run()


if __name__ == '__main__':
    main()