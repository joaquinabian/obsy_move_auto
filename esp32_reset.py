import subprocess


def reset_esp32(port="COM8", python_exe=r"C:\Python314\python.exe", timeout=30):
    """Reset the ESP32-C3 via USB-Serial/JTAG without writing its flash."""
    cmd = [python_exe, "-m", "esptool", "--chip", "esp32c3", "--port", port,
           "--before", "usb-reset", "--after", "watchdog-reset",
           "--no-stub", "read-mac"]
    result = subprocess.run(cmd, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True,
                            errors="replace", timeout=timeout,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    output = result.stdout.strip()
    if result.returncode:
        raise RuntimeError(f"esptool exit code {result.returncode}:\n{output}")
    return output


if __name__ == "__main__":
    print(reset_esp32())
