# kotlinx.serialization: keep the generated serializers of the API models.
-keepattributes *Annotation*, InnerClasses
-dontnote kotlinx.serialization.**
-keepclassmembers class app.redditlistener.** {
    *** Companion;
}
-keepclasseswithmembers class app.redditlistener.** {
    kotlinx.serialization.KSerializer serializer(...);
}
-if @kotlinx.serialization.Serializable class app.redditlistener.**
-keepclassmembers class <1> {
    static <1>$Companion Companion;
}

# OkHttp ships its own rules; these quiet optional platform warnings.
-dontwarn org.conscrypt.**
-dontwarn org.bouncycastle.**
-dontwarn org.openjsse.**
