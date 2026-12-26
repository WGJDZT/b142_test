import struct
import time
import serial

def calc_modbus_crc(data: bytes) -> int:
    """计算 Modbus CRC16"""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            if crc & 0x0001:
                crc = (crc >> 1) ^ 0xA001
            else:
                crc >>= 1
    return crc & 0xFFFF

class KPCDPacket:
    def __init__(self, src_mac=0x00, dst_mac=0xFE, src_port=0x40, dst_port=0x01, payload=b''):
        self.src_mac = src_mac
        self.dst_mac = dst_mac
        self.src_port = src_port
        self.dst_port = dst_port
        self.payload = payload

    def pack(self) -> bytes:
        """打包生成完整的二进制数据包"""
        length = len(self.payload) + 2  # LEN = SRC_PORT + DST_PORT + PAYLOAD
        if not 2 <= length <= 253:
            raise ValueError("PAYLOAD 长度必须为 0~251 字节")
        header = struct.pack('<BBBBB', self.src_mac, self.dst_mac, length, self.src_port, self.dst_port)
        raw_msg = header + self.payload
        crc = calc_modbus_crc(raw_msg)
        return raw_msg + struct.pack('<H', crc)

    @classmethod
    def unpack(cls, raw_bytes: bytes):
        """解包并校验 CRC"""
        if len(raw_bytes) < 7:
            raise ValueError("帧长度不足")
        
        src_mac, dst_mac, length, src_port, dst_port = struct.unpack('<BBBBB', raw_bytes[:5])
        if not 2 <= length <= 253 or len(raw_bytes) != length + 5:
            raise ValueError("LEN 非法或帧总长度不匹配")
        payload = raw_bytes[5: 3 + length]
        recv_crc = struct.unpack('<H', raw_bytes[3 + length: 5 + length])[0]
        
        calc_crc = calc_modbus_crc(raw_bytes[:3 + length])
        if recv_crc != calc_crc:
            raise ValueError(f"CRC 校验失败: 计算值 0x{calc_crc:04X}, 接收值 0x{recv_crc:04X}")

        return cls(src_mac, dst_mac, src_port, dst_port, payload)

class KPCDDriver:
    def __init__(self, port: str, baudrate: int = 115200, timeout: float = 0.5):
        self.port = port
        self.baudrate = baudrate
        self.timeout = timeout
        self.ser = serial.Serial(port, baudrate, timeout=timeout)

    def send_and_receive(self, packet: KPCDPacket, retries: int = 0) -> KPCDPacket:
        """发送命令帧并读取回复帧，含异常重试机制"""
        if retries < 0:
            raise ValueError("重试次数不能为负数")
        if packet.dst_mac == 0xFF:
            raise ValueError("单次请求/应答不支持广播目标")
        raw_request = packet.pack()
        for attempt in range(retries + 1):
            try:
                self.ser.reset_input_buffer()
                self.ser.write(raw_request)
                
                header = self.ser.read(5)
                if len(header) < 5:
                    if attempt == retries:
                        raise TimeoutError("等待响应超时（未收到头数据）")
                    continue
                    
                length = header[2]
                if not 2 <= length <= 253:
                    raise ValueError("响应 LEN 非法")
                rest = self.ser.read(length - 2 + 2)
                if len(rest) < length:
                    if attempt == retries:
                        raise TimeoutError("等待响应超时（数据包不完整）")
                    continue
                    
                response = KPCDPacket.unpack(header + rest)
                if (response.src_mac, response.dst_mac, response.src_port, response.dst_port) != (
                    packet.dst_mac, packet.src_mac, packet.dst_port, packet.src_port
                ):
                    raise ValueError("响应地址或端口与请求不匹配")
                return response
            except (ValueError, TimeoutError) as e:
                if attempt == retries:
                    raise e
                time.sleep(0.05)

    def autobaud_scan(self, dst_mac: int = 0xFE) -> int:
        """自动波特率扫描"""
        common_baudrates = [115200, 500000, 1000000, 2000000, 230400]
        print("开始扫描设备通信波特率...")
        previous_baud = self.ser.baudrate
        
        for baud in common_baudrates:
            try:
                self.ser.baudrate = baud
                pkt = KPCDPacket(src_mac=0x00, dst_mac=dst_mac, src_port=0x40, dst_port=0x01, payload=b'')
                self.send_and_receive(pkt)
                print(f"成功锁定波特率: {baud} bps")
                self.baudrate = baud
                return baud
            except (ValueError, TimeoutError, serial.SerialException):
                continue
        self.ser.baudrate = previous_baud
        raise ConnectionError("未能自动扫描到设备波特率，请检查物理连接。")

    def close(self):
        if self.ser.is_open:
            self.ser.close()
