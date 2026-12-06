import java.util.*;
public class Load {
  public static void main(String[] a) throws Exception {
    List<byte[]> keep = new ArrayList<>();
    Random r = new Random();
    while (true) {
      for (int i=0;i<2000;i++) { byte[] b = new byte[1024*r.nextInt(64)]; if (keep.size()<1500) keep.add(b); }
      Thread.sleep(5);
    }
  }
}
