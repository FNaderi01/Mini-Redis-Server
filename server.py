import socket
from main import MiniRedis
from resp import MiniRESP
from resp import ProtocolError, IncompleteRequest


def process_buffer(data : bytes, redis : MiniRedis, resp : MiniRESP) -> tuple[bytes, bytes, bool] :
    serRes = b""
    cmd : list[bytes]
    idx : int

    while True:
        try:
            cmd, idx = resp.parser(data)
        except IncompleteRequest:
            return serRes, data, False
        except ProtocolError as pe:
            msgBytes = str(pe).encode("utf-8")
            serRes += resp._serialize_error(msgBytes)
            return serRes, data, True

        try:
            res_type, res = redis.process_command(cmd)
        except ValueError as ve:
            msgBytes = str(ve).encode("utf-8")
            serRes += resp._serialize_error(msgBytes)
        except TypeError as te:
            msgBytes = str(te).encode("utf-8")
            serRes += resp._serialize_error(msgBytes)
            return serRes, data, True
        else :
            serRes += resp.serialize(res_type, res)

        data = data[idx:]
        if len(data) == 0 :
            break
    
    return serRes, data, False

def handle_client(server : socket.socket, redis : MiniRedis, resp : MiniRESP):
    conn, addr = server.accept()
    print(f"Connection from: {addr}")

    data : bytes = b""
    serRes : bytes

    while True:
        try:
            curData = conn.recv(1024)
        except OSError as ose:
            print(f"Socket error: {ose}")
            break

        if not curData:
            print(f"Client {addr} diconnected")
            break
        data += curData

        serRes, data, done = process_buffer(data, redis, resp)

        if len(serRes) > 0:
            try:
                conn.sendall(serRes)
            except OSError as ose:
                print(f"Failed to send response: {ose}")
                break

        if done:
            break

    print("Recieved:", data)
    conn.close()


def serve_forever(server : socket.socket, redis : MiniRedis, resp : MiniRESP) :
    while True:
        handle_client(server, redis, resp)
    
def main(host : str = "localhost", port : int = 6379) -> None :
    myRedis = MiniRedis()
    myResp = MiniRESP()
    
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind((host, port))
    server.listen(1)
    
    serve_forever(server, myRedis, myResp)


def server_program():
    HOST = 'localhost'
    PORT = 6379
    main(HOST, PORT)

if __name__ == "__main__":
    server_program()