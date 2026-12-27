import cv2
from getpass import getpass
from urllib.parse import quote

IP = "192.168.1.19"
USERNAME = "tugas-skripsi"
PASSWORD = getpass("Masukkan password kamera: ")

URL = (
    f"rtsp://{USERNAME}:{quote(PASSWORD, safe='')}"
    f"@{IP}:554/stream1"
)

camera = cv2.VideoCapture(URL, cv2.CAP_FFMPEG)

if not camera.isOpened():
    print("Koneksi kamera gagal.")
    raise SystemExit

print("Kamera berhasil terhubung.")
print("Tekan Q untuk keluar.")

try:
    while True:
        success, frame = camera.read()

        if not success:
            print("Gagal membaca frame.")
            break

        frame = cv2.resize(frame, (960, 540))
        cv2.imshow("CCTV Absensi - Tapo C200C", frame)

        if cv2.waitKey(1) & 0xFF == ord("q"):
            break
finally:
    camera.release()
    cv2.destroyAllWindows()