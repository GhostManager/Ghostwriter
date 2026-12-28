function connectNotifications(url, {onMessage, onOpen, onDenied}) {
    let retryDelay = 2000;
    function connect() {
        const socket = new WebSocket(url);
        let healthyTimer;
        socket.onopen = function () {
            healthyTimer = setTimeout(() => { retryDelay = 2000; }, 30000);
            if (onOpen) onOpen();
        };
        socket.onmessage = onMessage;
        socket.onclose = function (event) {
            clearTimeout(healthyTimer);
            if (event.code === 4403) {
                if (onDenied) onDenied();
                return;
            }
            setTimeout(connect, retryDelay);
            retryDelay = Math.min(retryDelay * 2, 30000);
        };
    }
    connect();
}

function connectReportNotifications(url, spinnerModal) {
    connectNotifications(url, {
        onOpen: () => spinnerModal.hide(),
        onMessage(event) {
            if (JSON.parse(event.data).message.status === 'success') {
                setTimeout(() => spinnerModal.hide(), 1000);
            }
        },
        onDenied() {
            spinnerModal.hide();
            displayToastTop({type: 'warning', title: 'Access ended', string: 'Access to report notifications has ended.'});
        },
    });
}
