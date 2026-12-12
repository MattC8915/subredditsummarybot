
export default function WebsocketListener(props) {
    let SockJs = require("sockjs-client");
    let Stomp = require("stomp-websocket");

    function registerWebsocket(callback) {
        let socket = SockJs("/redditSub")
        let stompClient = Stomp.over(socket);

        stompClient.connect({}, (frame) => {
            const transportUrl = new URL(stompClient.ws._transport.url, window.location.href);
            const match = transportUrl.pathname.match(/\/redditSub\/[^/]+\/([^/]+)\//);
            if (!match) return;
            const sessionId = match[1];

            stompClient.subscribe("/queue/redditSubscriptions-user" + sessionId, callback);
        })
    }

    return {registerWebsocket: registerWebsocket};
}