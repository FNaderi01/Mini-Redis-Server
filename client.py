import socket

def client_program() :
    HOST = 'localhost'
    PORT = 6379

    client = socket.socket()
    client.connect((HOST, PORT))
    
    msg = [b"*3\r\n$3\r\nSET\r\n$1\r\nk\r\n$4\r\nA\r\nB\r\n*1\r\n$4\r\npInG\r\n", 
           b"*1\r\n$4\r\nPING\r\n*2\r\n",
           b"$3\r\nGET\r\n$1\r\nk\r\n"]
    
    flag = True
    for i in  range(len(msg)):
        client.send(msg[i])
    
    resp = client.recv(1024)
    print("From server:", resp)
    client.close()
    
if __name__ == "__main__" :
    client_program()