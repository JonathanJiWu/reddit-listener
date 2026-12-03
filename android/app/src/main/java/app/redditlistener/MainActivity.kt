package app.redditlistener

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.material3.Text

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent { Text("Reddit Listener") }
    }

    companion object {
        const val EXTRA_ROUTE = "app.redditlistener.ROUTE"
    }
}
