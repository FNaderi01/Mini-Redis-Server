import socket
from main import MiniRedis
from resp import MiniRESP
from resp import ProtocolError, IncompleteRequest

myRedis = MiniRedis()
myResp = MiniRESP()

def accept_and_recv(server : socket) :
    conn, addr = server.accept()
    
    print(f"Connection from: {addr}")

    data : bytes = b""
    serRes : bytes
    idx = 0
    while True:
        curData = conn.recv(1024)
        print(curData)
        if not curData:
            print(f"Client {addr} diconnected")
            break
        data += curData
        try:
            serRes = b""
            while True:
                cmd, idx = myResp.parser(data)
                res_type, res = myRedis.process_command(cmd)
                temp = myResp.serialize(res_type, res)
                serRes += (temp)
                if(idx == len(data)):
                    break
                data = data[idx:]
            conn.sendall(serRes)
        except IncompleteRequest:
            continue


    print("Recieved:", data)

def server_program():
    HOST = 'localhost'
    PORT = 6379

    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind((HOST, PORT))
    server.listen(1)
    print("Listening ...")

    while True:
        accept_and_recv(server)

if __name__ == "__main__":
    server_program()