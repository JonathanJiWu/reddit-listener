# kotlinx.serialization: keep the generated serializers of the API models.
-keepattributes *Annotation*, InnerClasses
-dontnote kotlinx.serialization.**
-keepclassmembers class app.forumlistener.** {
    *** Companion;
}
-keepclasseswithmembers class app.forumlistener.** {
    kotlinx.serialization.KSerializer serializer(...);
}
-if @kotlinx.serialization.Serializable class app.forumlistener.**
-keepclassmembers class <1> {
    static <1>$Companion Companion;
}

# OkHttp ships its own rules; these quiet optional platform warnings.
-dontwarn org.conscrypt.**
-dontwarn org.bouncycastle.**
-dontwarn org.openjsse.**
