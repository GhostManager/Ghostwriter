function connectReportNotifications(url, spinnerModal) {
    let retryDelay = 2000;

    function connect() {
        const socket = new WebSocket(url);
        socket.onopen = function () {
            retryDelay = 2000;
            spinnerModal.hide();
        };
        socket.onmessage = function (event) {
            if (JSON.parse(event.data).message.status === 'success') {
                setTimeout(() => spinnerModal.hide(), 1000);
            }
        };
        socket.onclose = function (event) {
            if (event.code === 4403) {
                spinnerModal.hide();
                displayToastTop({type: 'warning', title: 'Access ended', string: 'Access to report notifications has ended.'});
                return;
            }
            setTimeout(connect, retryDelay);
            retryDelay = Math.min(retryDelay * 2, 30000);
        };
    }

    connect();
}
