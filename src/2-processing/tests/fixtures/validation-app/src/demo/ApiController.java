package demo;
import org.springframework.web.bind.annotation.*;
@RestController
@RequestMapping("/api")
public class ApiController {
  @PostMapping("/owners") public void owner(@RequestBody OwnerDto body) {}
  @PostMapping("/vets") public void vet(@RequestBody VetDto body) {}
  @PostMapping("/bookings") public void booking(@RequestBody BookingDto body) {}
  @GetMapping("/cart") public void cart(@RequestHeader("X-Owner-Id") String ownerId, @RequestParam String keyword,
      @RequestParam(required = false) int page, @RequestParam(defaultValue = "5") int size,
      @RequestParam(name = "kind") Status status, @RequestParam java.util.Optional<String> note) {}
}
