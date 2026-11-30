' Keeps manedeveloper.onrender.com awake while this computer is on.
' Task Scheduler runs it every five minutes; nothing appears on screen.
Option Explicit

Dim http
On Error Resume Next
Set http = CreateObject("MSXML2.ServerXMLHTTP.6.0")
http.setTimeouts 5000, 5000, 10000, 20000
http.Open "GET", "https://manedeveloper.onrender.com/health", False
http.Send
On Error GoTo 0
