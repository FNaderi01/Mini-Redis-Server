import socket
from main import MiniRedis
from resp import MiniRESP
from resp import ProtocolError, IncompleteRequest


def process_buffer(data : bytes, redis : MiniRedis, resp : MiniRESP) -> tuple[bytes, bytes, bool] :
    serRes = b""
    try:
        while True:
            cmd, idx = resp.parser(data)
            res_type, res = redis.process_command(cmd)
            temp = resp.serialize(res_type, res)
            serRes += (temp)
            data = data[idx:]
            if len(data) == 0 :
                break
    except IncompleteRequest:
        pass
    
    return serRes, data, False

def handle_client(server : socket.socket, redis : MiniRedis, resp : MiniRESP):
    conn, addr = server.accept()
        
    print(f"Connection from: {addr}")

    data : bytes = b""
    serRes : bytes
    idx = 0
    while True:
        curData = conn.recv(1024)
        if not curData:
            print(f"Client {addr} diconnected")
            break
        data += curData

        serRes, data, done = process_buffer(data, redis, resp)

        if len(serRes) > 0:
            conn.sendall(serRes)

        if done :
            break

    print("Recieved:", data)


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