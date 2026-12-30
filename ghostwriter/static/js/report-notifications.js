function connectNotifications(url, {onMessage, onOpen, onDenied}) {
    const initialDelay = 2000;
    const maximumDelay = 30000;
    const healthyInterval = 30000;
    let retryDelay = initialDelay;
    function connect() {
        const socket = new WebSocket(url);
        let healthyTimer;
        socket.onopen = function () {
            healthyTimer = setTimeout(() => { retryDelay = initialDelay; }, healthyInterval);
            if (onOpen) onOpen();
        };
        socket.onmessage = onMessage;
        socket.onclose = function (event) {
            clearTimeout(healthyTimer);
            if (event.code === 4403) {
                if (onDenied) onDenied();
                return;
            }
            setTimeout(connect, Math.floor(retryDelay * (0.5 + Math.random() / 2)));
            retryDelay = Math.min(retryDelay * 2, maximumDelay);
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
