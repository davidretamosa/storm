import org.apache.jmeter.protocol.http.control.Header
import org.apache.jmeter.protocol.http.control.HeaderManager

// Get the headers selected for the request
def headers = vars.getObject("stormHeaders") ?: [:]

// Get the sampler's header manager
def manager = sampler.getHeaderManager()

if (manager == null) {
    manager = new HeaderManager()
    sampler.setHeaderManager(manager)
}

// Remove the dynamic headers of the previous run
def previousHeaders = vars.getObject("stormPreviousHeaders") ?: []

previousHeaders.each { name ->
    manager.removeHeaderNamed(name)
}

// Add the selected headers
headers.each { name, values ->
    manager.removeHeaderNamed(name)

    values.each { value ->
        manager.add(new Header(
            name.toString(),
            value.toString()
        ))
    }
}

// Save the names for the next request
vars.putObject(
    "stormPreviousHeaders",
    headers.keySet().toList()
)