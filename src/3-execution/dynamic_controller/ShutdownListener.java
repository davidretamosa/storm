
import java.io.IOException;
import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.InetAddress;
import java.net.SocketException;
import java.nio.charset.StandardCharsets;

public class ShutdownListener implements AutoCloseable {

    private final DatagramSocket socket;
    private final Thread listenerThread;

    private volatile boolean stopRequested = false;
    private volatile boolean forceStopRequested = false;

    public ShutdownListener() throws SocketException {

        // JMeter listens for shutdown commands on UDP port 4445
        socket = new DatagramSocket(
            4445,
            InetAddress.getLoopbackAddress()
        );

        listenerThread = new Thread(
            this::listen,
            "storm-shutdown-listener"
        );

        listenerThread.setDaemon(true);
    }

    public void start() {
        listenerThread.start();
    }

    private void listen() {

        byte[] buffer = new byte[128];

        while (!socket.isClosed()) {

            DatagramPacket packet = new DatagramPacket(
                buffer,
                buffer.length
            );

            try {
                socket.receive(packet);

                if (!packet.getAddress().isLoopbackAddress()) {
                    continue;
                }

                String command = new String(
                    packet.getData(),
                    packet.getOffset(),
                    packet.getLength(),
                    StandardCharsets.US_ASCII
                );

                if ("Shutdown".equals(command)) {

                    stopRequested = true;
                    System.out.println(
                        "External graceful shutdown requested"
                    );

                } else if ("StopTestNow".equals(command)) {

                    forceStopRequested = true;
                    stopRequested = true;

                    System.out.println(
                        "External immediate stop requested"
                    );
                }

            } catch (SocketException e) {
                if (!socket.isClosed()) {
                    System.err.println(e.getMessage());
                }
            } catch (IOException e) {
                System.err.println(e.getMessage());
            }
        }
    }

    public boolean isStopRequested() {
        return stopRequested;
    }

    public boolean isForceStopRequested() {
        return forceStopRequested;
    }

    @Override
    public void close() {
        socket.close();
    }
}
