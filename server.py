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
            serRes += resp.serialize_error(str(pe))
            return serRes, data, True

        try:
            res_type, res = redis.process_command(cmd)
        except ValueError as ve:
            serRes += resp.serialize_error(str(ve))
        except TypeError as te:
            serRes += resp.serialize_error(str(te))
            return serRes, data, True
        else :
            serRes += resp.serialize(res_type, res)

        data = data[idx:]
        if len(data) == 0 :
            break

    return serRes, data, False

def handle_client(conn : socket.socket, addr,  redis : MiniRedis, resp : MiniRESP):
    data : bytes = b""
    serRes : bytes

    with conn:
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
                # Best-effort error delivery: send end-of-stream right after the replies
                try:
                    conn.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
                break

def serve_forever(server : socket.socket, redis : MiniRedis, resp : MiniRESP) :
    while True:
        try:
            conn, addr = server.accept()
        except OSError as e:
            print(f"{e}")
            break

        try:
            print(f"Connection from: {addr}")
            handle_client(conn, addr, redis, resp)
        except Exception as e:
            print(f"Client error {e}")
    
def serve(host : str = "localhost", port : int = 6379) -> None :
    myRedis = MiniRedis()
    myResp = MiniRESP()
    
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server :
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind((host, port))
        server.listen(1)
        serve_forever(server, myRedis, myResp)


def server_program():
    HOST = 'localhost'
    PORT = 6379
    serve(HOST, PORT)

if __name__ == "__main__":
    server_program()